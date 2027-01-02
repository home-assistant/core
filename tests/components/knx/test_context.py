"""Test KNX context propagation through Home Assistant automations."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_capture_events,
    async_fire_time_changed,
)
from xknx.core import XknxConnectionState, XknxConnectionType
from xknx.telegram import Telegram, TelegramDirection
from xknx.telegram.apci import GroupValueResponse, GroupValueWrite

from homeassistant.components.knx.const import DOMAIN, EVENT_KNX_STATE_CHANGED
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component

from .conftest import KNXTestKit

LIGHT_ENTITY_ID = "light.test"
SWITCH_ENTITY_ID = "switch.test"
COVER_ENTITY_ID = "cover.test"


async def test_knx_automation_cover_context(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Keep automation attribution through travel beyond HA's recent-context window."""
    await knx.setup_integration(
        {
            "switch": {"name": "trigger", "address": "1/1/1"},
            "cover": {
                "name": "test",
                "move_long_address": "2/0/1",
                "stop_address": "2/0/2",
                "position_state_address": "2/0/4",
                "travelling_time_down": 12,
                "travelling_time_up": 12,
            },
        },
        state_updater=False,
    )
    await knx.receive_response("2/0/4", (0,))
    await knx.receive_response("1/1/1", False)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "KNX switch moves cover",
                    "triggers": [
                        {"trigger": "state", "entity_id": "switch.trigger", "to": "on"}
                    ],
                    "actions": [
                        {
                            "action": "cover.set_cover_position",
                            "target": {"entity_id": COVER_ENTITY_ID},
                            "data": {"position": 50},
                        }
                    ],
                }
            ]
        },
    )
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    automations = async_capture_events(hass, "automation_triggered")
    states = async_capture_events(hass, "state_changed")
    outgoing: list[Telegram] = []

    def collect(telegram: Telegram) -> None:
        if telegram.direction is TelegramDirection.OUTGOING:
            outgoing.append(telegram)

    knx.xknx.telegram_queue.register_telegram_received_cb(
        collect, match_for_outgoing=True
    )
    freezer.tick(timedelta(seconds=1))
    await knx.receive_write("1/1/1", True, source="1.1.23")
    await knx.assert_write("2/0/1", True)
    assert len(automations) == 1
    action_context = automations[0].context
    assert action_context.parent_id == events[0].context.id
    assert hass.states.get(COVER_ENTITY_ID).context is action_context
    assert len(events) == 1

    freezer.tick(timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == "closing"
    assert hass.states.get(COVER_ENTITY_ID).context is action_context
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await knx.assert_write("2/0/2", True)
    assert len(outgoing) == 2
    assert all(telegram.context is action_context for telegram in outgoing)
    cover_states = [
        event.data["new_state"]
        for event in states
        if event.data["entity_id"] == COVER_ENTITY_ID
    ]
    assert len(cover_states) >= 3
    assert all(state.context.id == action_context.id for state in cover_states)
    assert len(events) == 1


async def test_direct_cover_sender(
    hass: HomeAssistant, knx: KNXTestKit, freezer: FrozenDateTimeFactory
) -> None:
    """One incoming telegram retains its sender across delayed travel updates."""
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": "2/0/1",
                "position_state_address": "2/0/4",
                "travelling_time_down": 12,
            }
        },
        state_updater=False,
    )
    await knx.receive_response("2/0/4", (0,))
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("2/0/1", True, source="1.1.24")
    assert len(events) == 1
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context
    freezer.tick(timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context
    assert len(events) == 1


@pytest.mark.parametrize(
    ("address", "response", "telegram_type"),
    [
        pytest.param("1/1/1", False, GroupValueWrite, id="write"),
        pytest.param("1/1/1", True, GroupValueResponse, id="response"),
        pytest.param("1/1/2", True, GroupValueResponse, id="status-response"),
    ],
)
async def test_knx_send_context(
    hass: HomeAssistant,
    knx: KNXTestKit,
    address: str,
    response: bool,
    telegram_type: type[GroupValueWrite | GroupValueResponse],
) -> None:
    """Keep the caller's context when knx.send changes a light's state."""
    await knx.setup_integration(
        {"light": {"name": "test", "address": "1/1/1", "state_address": "1/1/2"}},
        state_updater=False,
    )
    await knx.receive_response("1/1/2", False)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    context = Context(parent_id=Context().id)

    await hass.services.async_call(
        DOMAIN,
        "send",
        {"address": address, "payload": True, "response": response},
        blocking=True,
        context=context,
    )
    await knx.assert_telegram(address, True, telegram_type)
    state = hass.states.get(LIGHT_ENTITY_ID)
    assert state.state == "on"
    assert state.context is context
    assert not events


@pytest.mark.parametrize(
    (
        "platform",
        "config",
        "initial_payload",
        "service_name",
        "service_data",
        "write_payload",
        "feedback_payload",
        "expected_state",
    ),
    [
        pytest.param(
            "light",
            {
                "address": "1/1/1",
                "state_address": "1/1/2",
                "brightness_address": "1/1/3",
            },
            False,
            "turn_on",
            {"brightness": 128},
            (128,),
            True,
            "on",
            id="dimmer",
        ),
        pytest.param(
            "cover",
            {
                "move_long_address": "1/1/1",
                "position_address": "1/1/3",
                "position_state_address": "1/1/2",
            },
            (0,),
            "set_cover_position",
            {"position": 0},
            (255,),
            (255,),
            "closed",
            id="cover",
        ),
    ],
)
async def test_service_feedback_context(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    platform: str,
    config: ConfigType,
    initial_payload: int | tuple[int, ...],
    service_name: str,
    service_data: dict[str, int],
    write_payload: int | tuple[int, ...],
    feedback_payload: int | tuple[int, ...],
    expected_state: str,
) -> None:
    """Actuator feedback completing an HA action retains its cause."""
    await knx.setup_integration(
        {platform: {"name": "test", **config}}, state_updater=False
    )
    await knx.receive_response("1/1/2", initial_payload)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    context = Context(parent_id=Context().id)
    entity_id = f"{platform}.test"
    await hass.services.async_call(
        platform,
        service_name,
        {"entity_id": entity_id, **service_data},
        blocking=True,
        context=context,
    )
    await knx.assert_write("1/1/3", write_payload)
    freezer.tick(timedelta(milliseconds=100))
    await knx.receive_write("1/1/2", feedback_payload, source="1.1.40")
    assert hass.states.get(entity_id).state == expected_state
    assert hass.states.get(entity_id).context is context
    assert not events


async def test_brightness_feedback_automation_context(
    hass: HomeAssistant, knx: KNXTestKit, freezer: FrozenDateTimeFactory
) -> None:
    """Attribute feedback preserves automation ancestry without extending the window."""
    await knx.setup_integration(
        {
            "light": {
                "name": "test",
                "address": "1/1/1",
                "brightness_address": "1/1/3",
                "brightness_state_address": "1/1/4",
            }
        },
        state_updater=False,
    )
    await knx.receive_response("1/1/1", False)
    await knx.receive_response("1/1/4", (0,))
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "Brightness observer",
                    "triggers": [
                        {
                            "trigger": "numeric_state",
                            "entity_id": LIGHT_ENTITY_ID,
                            "attribute": "brightness",
                            "above": 100,
                        }
                    ],
                    "actions": [{"event": "brightness_observed"}],
                }
            ]
        },
    )
    await hass.async_block_till_done()
    automations = async_capture_events(hass, "automation_triggered")
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    context = Context(parent_id=Context().id)
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": LIGHT_ENTITY_ID},
        blocking=True,
        context=context,
    )
    await knx.assert_write("1/1/1", True)
    freezer.tick(timedelta(seconds=4))
    await knx.receive_write("1/1/4", (128,), source="1.1.40")
    assert len(automations) == 1
    assert automations[0].context.parent_id == context.id
    assert hass.states.get(LIGHT_ENTITY_ID).context is context
    assert not events
    freezer.tick(timedelta(seconds=2))
    await knx.receive_write("1/1/1", False, source="1.1.23")
    assert len(events) == 1
    assert hass.states.get(LIGHT_ENTITY_ID).context is events[0].context


@pytest.mark.parametrize("elapsed", [0, 10])
async def test_direct_action_does_not_reuse_sender(
    hass: HomeAssistant, knx: KNXTestKit, freezer: FrozenDateTimeFactory, elapsed: int
) -> None:
    """A new action without a service context must not inherit a KNX sender."""
    await knx.setup_integration(
        {"switch": {"name": "test", "address": "1/1/1"}}, state_updater=False
    )
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("1/1/1", True, source="1.1.23")
    previous = hass.states.get(SWITCH_ENTITY_ID).context
    entity = hass.data["switch"].get_entity(SWITCH_ENTITY_ID)
    freezer.tick(timedelta(seconds=elapsed))
    await entity.async_turn_off()
    await knx.assert_write("1/1/1", False)
    assert hass.states.get(SWITCH_ENTITY_ID).state == "off"
    assert hass.states.get(SWITCH_ENTITY_ID).context.id != previous.id
    assert len(events) == 1


async def test_direct_action_does_not_reuse_expired_service(
    hass: HomeAssistant, knx: KNXTestKit, freezer: FrozenDateTimeFactory
) -> None:
    """Feedback must not make an expired service context valid for a new action."""
    await knx.setup_integration(
        {"switch": {"name": "test", "address": "1/1/1"}}, state_updater=False
    )
    context = Context(parent_id=Context().id)
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": SWITCH_ENTITY_ID},
        blocking=True,
        context=context,
    )
    await knx.assert_write("1/1/1", True)
    freezer.tick(timedelta(seconds=10))
    entity = hass.data["switch"].get_entity(SWITCH_ENTITY_ID)
    await entity.async_turn_off()
    await knx.assert_write("1/1/1", False)
    state = hass.states.get(SWITCH_ENTITY_ID)
    assert state.state == "off"
    assert state.context.id != context.id
    assert state.context.parent_id is None


@pytest.mark.parametrize("platform", ["light", "switch"])
@pytest.mark.parametrize("elapsed", [0, 1, 4])
async def test_command_supersedes_recent_service(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    platform: str,
    elapsed: int,
) -> None:
    """A physical command takes over even while the HA service is recent."""
    await knx.setup_integration(
        {platform: {"name": "test", "address": "1/1/1", "state_address": "1/1/2"}},
        state_updater=False,
    )
    await knx.receive_response("1/1/2", False)
    context = Context(parent_id=Context().id)
    entity_id = f"{platform}.test"
    await hass.services.async_call(
        platform, "turn_on", {"entity_id": entity_id}, blocking=True, context=context
    )
    await knx.assert_write("1/1/1", True)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=elapsed))
    await knx.receive_write("1/1/1", False, source="1.1.23")
    assert len(events) == 1
    assert hass.states.get(entity_id).context is events[0].context
    assert events[0].data["source"] == "1.1.23"

    # An autonomous actuator change must not resurrect the superseded HA cause.
    await knx.receive_write("1/1/2", True, source="1.1.40")
    assert len(events) == 2
    assert hass.states.get(entity_id).context is events[1].context
    assert events[1].data["source"] == "1.1.40"


@pytest.fixture
async def moving_cover(hass: HomeAssistant, knx: KNXTestKit) -> Context:
    """Start a sixty-second HA cover movement with a known position."""
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": ["2/0/1", "2/0/8"],
                "position_address": "2/0/3",
                "stop_address": "2/0/2",
                "position_state_address": "2/0/4",
                "travelling_time_down": 60,
                "travelling_time_up": 60,
            }
        },
        state_updater=False,
    )
    await knx.receive_response("2/0/4", (0,))
    context = Context(parent_id=Context().id)
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": COVER_ENTITY_ID},
        blocking=True,
        context=context,
    )
    await knx.assert_write("2/0/1", True)
    assert hass.states.get(COVER_ENTITY_ID).context is context
    return context


async def test_cover_late_feedback(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
) -> None:
    """Final feedback keeps the HA cause after a long movement."""
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=59.5))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert hass.states.get(COVER_ENTITY_ID).context is moving_cover
    assert not events


@pytest.mark.parametrize(("elapsed", "preserved"), [(0.5, True), (2, False)])
async def test_cover_feedback_after_calculated_end(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
    elapsed: float,
    preserved: bool,
) -> None:
    """Feedback has a bounded grace period after the calculated end."""
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    freezer.tick(timedelta(seconds=elapsed))
    await knx.receive_write("2/0/4", (128,), source="1.1.40")
    assert (hass.states.get(COVER_ENTITY_ID).context is moving_cover) is preserved


@pytest.mark.parametrize("address", ["2/0/1", "2/0/8"])
async def test_cover_direction_change_and_feedback(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
    address: str,
) -> None:
    """A direct or passive command replaces the cause and travel deadline."""
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=1))
    await knx.receive_write(address, False, source="1.1.23")
    assert hass.states.get(COVER_ENTITY_ID).state == "opening"
    assert len(events) == 1
    manual_context = events[0].context
    assert manual_context is not moving_cover
    assert hass.states.get(COVER_ENTITY_ID).context is manual_context
    freezer.tick(timedelta(seconds=0.5))
    await knx.receive_write("2/0/4", (0,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is manual_context
    assert len(events) == 1
    freezer.tick(timedelta(seconds=3))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is events[-1].context
    assert events[-1].data["source"] == "1.1.40"
    assert len(events) == 2


async def test_cover_stop_and_feedback(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
) -> None:
    """A stop replaces the service cause and shortens the feedback window."""
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=1))
    await knx.receive_write("2/0/2", True, source="1.1.23")
    assert hass.states.get(COVER_ENTITY_ID).state == "open"
    assert len(events) == 1
    manual_context = events[0].context
    assert manual_context is not moving_cover
    assert hass.states.get(COVER_ENTITY_ID).context is manual_context
    freezer.tick(timedelta(seconds=0.5))
    await knx.receive_write("2/0/4", (4,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is manual_context
    freezer.tick(timedelta(seconds=1))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is events[-1].context
    assert events[-1].data["source"] == "1.1.40"
    assert len(events) == 2


async def test_cover_feedback_renews_deadline_while_traveling(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
) -> None:
    """Accepted position reports adjust the deadline, but a confirmed end closes it."""
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=59))
    # Halfway after 59 seconds: XKNX now expects another 30 seconds of travel.
    await knx.receive_write("2/0/4", (128,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is moving_cover
    freezer.tick(timedelta(seconds=25))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert hass.states.get(COVER_ENTITY_ID).context is moving_cover
    assert not events

    freezer.tick(timedelta(seconds=2))
    await knx.receive_write("2/0/4", (0,), source="1.1.40")
    assert len(events) == 1
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context
    assert events[0].data["source"] == "1.1.40"


async def test_new_cover_service_replaces_travel_cause(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
) -> None:
    """A second HA action supersedes the cause and deadline of the first."""
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=10))
    context = Context(parent_id=Context().id)
    await hass.services.async_call(
        "cover",
        "open_cover",
        {"entity_id": COVER_ENTITY_ID},
        blocking=True,
        context=context,
    )
    await knx.assert_write("2/0/1", False)
    assert context is not moving_cover
    assert hass.states.get(COVER_ENTITY_ID).context is context
    freezer.tick(timedelta(seconds=9.5))
    await knx.receive_write("2/0/4", (0,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is context
    assert not events
    freezer.tick(timedelta(seconds=3))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert len(events) == 1
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context


async def test_unknown_cover_position_has_no_long_feedback_window(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Without an estimated travel, late feedback does not claim the HA cause."""
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": "2/0/1",
                "position_state_address": "2/0/4",
            }
        },
        state_updater=False,
    )
    context = Context(parent_id=Context().id)
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": COVER_ENTITY_ID},
        blocking=True,
        context=context,
    )
    await knx.assert_write("2/0/1", True)
    freezer.tick(timedelta(seconds=10))
    await knx.receive_write("2/0/4", (128,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is not context


@pytest.mark.parametrize("platform", ["light", "switch"])
@pytest.mark.parametrize("state_address", ["1/1/2", "1/1/4"])
async def test_feedback_window_does_not_slide(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    platform: str,
    state_address: str,
) -> None:
    """Active and passive status addresses retain only a recent service cause."""
    await knx.setup_integration(
        {
            platform: {
                "name": "test",
                "address": "1/1/1",
                "state_address": ["1/1/2", "1/1/4"],
            }
        },
        state_updater=False,
    )
    await knx.receive_response("1/1/2", False)
    entity_id = f"{platform}.test"
    context = Context(parent_id=Context().id)
    await hass.services.async_call(
        platform,
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
        context=context,
    )
    await knx.assert_write("1/1/1", True)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=4))
    await knx.receive_write(state_address, False, source="1.1.40")
    assert hass.states.get(entity_id).context is context
    assert not events
    freezer.tick(timedelta(seconds=2))
    await knx.receive_write(state_address, True, source="1.1.40")
    assert len(events) == 1
    assert hass.states.get(entity_id).context is events[0].context


@pytest.mark.parametrize("platform", ["light", "switch"])
async def test_shared_command_status_address_is_command(
    hass: HomeAssistant,
    knx: KNXTestKit,
    platform: str,
) -> None:
    """A shared address cannot distinguish feedback from a new command."""
    await knx.setup_integration(
        {platform: {"name": "test", "address": "1/1/1", "state_address": "1/1/1"}},
        state_updater=False,
    )
    await knx.receive_response("1/1/1", False)
    entity_id = f"{platform}.test"
    context = Context(parent_id=Context().id)
    await hass.services.async_call(
        platform,
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
        context=context,
    )
    await knx.assert_write("1/1/1", True)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("1/1/1", False, source="1.1.40")
    assert len(events) == 1
    assert hass.states.get(entity_id).context is events[0].context
    assert events[0].data["source"] == "1.1.40"


async def test_bus_cover_cause_survives_long_travel(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
) -> None:
    """Late feedback keeps the wall switch cause after a manually restarted travel."""
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=1))
    await knx.receive_write("2/0/2", True, source="1.1.23")
    await knx.receive_write("2/0/1", True, source="1.1.24")
    assert len(events) == 2
    manual_context = events[1].context
    assert manual_context is not moving_cover
    assert hass.states.get(COVER_ENTITY_ID).context is manual_context
    freezer.tick(timedelta(seconds=58.5))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert hass.states.get(COVER_ENTITY_ID).context is manual_context
    assert len(events) == 2
    assert events[1].data["source"] == "1.1.24"


@pytest.mark.parametrize("platform", ["light", "switch"])
async def test_repeated_command_without_device_update(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    platform: str,
) -> None:
    """An unchanged command cannot replace the cause without a device callback."""
    await knx.setup_integration(
        {platform: {"name": "test", "address": "1/1/1", "state_address": "1/1/2"}},
        state_updater=False,
    )
    await knx.receive_response("1/1/2", False)
    entity_id = f"{platform}.test"
    context = Context(parent_id=Context().id)
    await hass.services.async_call(
        platform, "turn_on", {"entity_id": entity_id}, blocking=True, context=context
    )
    await knx.assert_write("1/1/1", True)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    freezer.tick(timedelta(seconds=1))
    await knx.receive_write("1/1/1", True, source="1.1.23")
    assert hass.states.get(entity_id).state == "on"
    assert hass.states.get(entity_id).context is context
    assert not events

    # The unobserved command also leaves the recent-service feedback window intact.
    await knx.receive_write("1/1/2", False, source="1.1.40")
    assert hass.states.get(entity_id).state == "off"
    assert hass.states.get(entity_id).context is context
    assert not events


@pytest.mark.parametrize(
    ("elapsed", "state_before_feedback"),
    [
        pytest.param(19.9, "closing", id="feedback-first"),
        pytest.param(20.5, "open", id="timer-first"),
    ],
)
async def test_cover_retarget_keeps_sender(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    elapsed: float,
    state_before_feedback: str,
) -> None:
    """A new target retains its sender even without a direction change."""
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": "2/0/1",
                "position_address": "2/0/3",
                "position_state_address": "2/0/4",
                "travelling_time_down": 60,
                "travelling_time_up": 60,
            }
        },
        state_updater=False,
    )
    await knx.receive_response("2/0/4", (0,))
    await knx.receive_write("2/0/1", True, source="1.1.22")
    freezer.tick(timedelta(seconds=10))
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("2/0/3", (128,), source="1.1.23")
    assert hass.states.get(COVER_ENTITY_ID).state == "closing"
    assert not events
    freezer.tick(timedelta(seconds=elapsed))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == state_before_feedback
    await knx.receive_write("2/0/4", (128,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "open"
    assert len(events) == 1
    assert events[0].data["source"] == "1.1.23"
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context


@pytest.mark.parametrize(
    ("target", "payload", "elapsed", "recent"),
    [
        pytest.param(70, 76, 3, True, id="new-target"),
        pytest.param(80, 51, 3, True, id="same-target"),
        pytest.param(70, 76, 5.5, False, id="timer-does-not-renew"),
    ],
)
async def test_repeated_cover_group_command(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    target: int,
    payload: int,
    elapsed: float,
    recent: bool,
) -> None:
    """Only a new group command renews the cause from the same automation run."""
    await knx.setup_integration(
        {
            "cover": [
                {
                    "name": "test",
                    "position_address": ["2/0/3", "2/0/9"],
                    "position_state_address": "2/0/4",
                    "travelling_time_down": 10,
                },
                {"name": "central", "position_address": "2/0/9"},
            ]
        },
        state_updater=False,
    )
    await knx.receive_response("2/0/4", (0,))
    context = Context()

    async def set_target(position: int) -> None:
        await hass.services.async_call(
            "cover",
            "set_cover_position",
            {"entity_id": "cover.central", "position": position},
            blocking=True,
            context=context,
        )

    await set_target(80)
    await knx.assert_write("2/0/9", (51,))
    freezer.tick(timedelta(seconds=2))
    await knx.receive_write("2/0/4", (51,), source="1.1.40")
    freezer.tick(timedelta(seconds=4))
    await set_target(target)
    await knx.assert_write("2/0/9", (payload,))
    freezer.tick(timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=elapsed - 1))
    await knx.receive_write("2/0/4", (payload + 3,), source="1.1.40")
    state = hass.states.get(COVER_ENTITY_ID)
    assert state.attributes["current_position"] == target - 1
    assert (state.context is context) is recent


@pytest.mark.parametrize(
    ("first_target", "first_address", "delay", "reuse_context"),
    [
        pytest.param(
            LIGHT_ENTITY_ID, "1/1/1", 0, False, id="replace-individual-action"
        ),
        pytest.param("light.central", "1/1/9", 6, True, id="renew-group-action"),
    ],
)
async def test_group_command_feedback_context(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    first_target: str,
    first_address: str,
    delay: int,
    reuse_context: bool,
) -> None:
    """Feedback follows the latest group command, even in the same automation run."""
    await knx.setup_integration(
        {
            "light": [
                {
                    "name": "test",
                    "address": ["1/1/1", "1/1/9"],
                    "brightness_address": "1/1/3",
                    "brightness_state_address": "1/1/4",
                },
                {"name": "central", "address": "1/1/9"},
            ]
        },
        state_updater=False,
    )
    await knx.receive_response("1/1/1", True)
    await knx.receive_response("1/1/4", (0,))
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "Group feedback observer",
                    "triggers": [
                        {
                            "trigger": "numeric_state",
                            "entity_id": LIGHT_ENTITY_ID,
                            "attribute": "brightness",
                            "above": 100,
                        }
                    ],
                    "actions": [{"event": "brightness_observed"}],
                }
            ]
        },
    )
    await hass.async_block_till_done()
    automations = async_capture_events(hass, "automation_triggered")
    old_context = Context()
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": first_target},
        blocking=True,
        context=old_context,
    )
    await knx.assert_write(first_address, False)
    freezer.tick(timedelta(seconds=delay))
    new_context = old_context if reuse_context else Context()
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": "light.central"},
        blocking=True,
        context=new_context,
    )
    await knx.assert_write("1/1/9", True)
    assert hass.states.get(LIGHT_ENTITY_ID).context is new_context
    freezer.tick(timedelta(milliseconds=100))
    await knx.receive_write("1/1/4", (128,), source="1.1.40")
    assert hass.states.get(LIGHT_ENTITY_ID).context is new_context
    assert len(automations) == 1
    assert automations[0].context.parent_id == new_context.id
    freezer.tick(timedelta(seconds=5))
    await knx.receive_write("1/1/4", (0,), source="1.1.40")
    assert hass.states.get(LIGHT_ENTITY_ID).context is not new_context
    assert hass.states.get(LIGHT_ENTITY_ID).context is not old_context


async def test_delayed_rgb_initial_responses(
    hass: HomeAssistant, knx: KNXTestKit, freezer: FrozenDateTimeFactory
) -> None:
    """Learning separate color channels is not a new action."""
    await knx.setup_integration(
        {
            "light": {
                "name": "test",
                "individual_colors": {
                    "red": {"brightness_address": "1/1/3"},
                    "green": {"brightness_address": "1/1/5"},
                    "blue": {"brightness_address": "1/1/7"},
                },
            }
        },
        state_updater=False,
    )
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    for address, value in (("1/1/3", 0), ("1/1/5", 128), ("1/1/7", 0)):
        await knx.receive_response(address, (value,))
        freezer.tick(timedelta(seconds=0.3))
        async_fire_time_changed(hass)
        await knx.xknx.task_registry.block_till_done()
        await hass.async_block_till_done()
        assert not events
    assert hass.states.get(LIGHT_ENTITY_ID).state == "on"
    await knx.receive_response("1/1/5", (0,))
    freezer.tick(timedelta(seconds=0.3))
    async_fire_time_changed(hass)
    await knx.xknx.task_registry.block_till_done()
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT_ENTITY_ID).state == "off"
    assert len(events) == 1


async def test_rgb_initial_responses_before_main_switch(
    hass: HomeAssistant, knx: KNXTestKit, freezer: FrozenDateTimeFactory
) -> None:
    """Color responses must not initialize a configured main switch."""
    await knx.setup_integration(
        {
            "light": {
                "name": "test",
                "address": "1/1/1",
                "individual_colors": {
                    "red": {"brightness_address": "1/1/3"},
                    "green": {"brightness_address": "1/1/5"},
                    "blue": {"brightness_address": "1/1/7"},
                },
            }
        },
        state_updater=False,
    )
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    for address, value in (("1/1/3", 128), ("1/1/5", 0), ("1/1/7", 0)):
        await knx.receive_response(address, (value,))
        freezer.tick(timedelta(seconds=0.3))
        async_fire_time_changed(hass)
        await knx.xknx.task_registry.block_till_done()
        await hass.async_block_till_done()
    assert hass.states.get(LIGHT_ENTITY_ID).state == "on"
    assert not events

    await knx.receive_response("1/1/1", False)
    assert hass.states.get(LIGHT_ENTITY_ID).state == "off"
    assert not events

    await knx.receive_write("1/1/1", True, source="1.1.23")
    assert hass.states.get(LIGHT_ENTITY_ID).state == "on"
    assert len(events) == 1
    assert events[0].data["source"] == "1.1.23"
    assert hass.states.get(LIGHT_ENTITY_ID).context is events[0].context


@pytest.mark.parametrize(
    ("elapsed", "recent"), [(0.1, True), (1.2, True), (6.0, False)]
)
async def test_cover_tilt_feedback_during_automated_travel(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    elapsed: float,
    recent: bool,
) -> None:
    """A travel timer must not replace a newer tilt action's feedback cause."""
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": "2/0/1",
                "position_state_address": "2/0/4",
                "angle_address": "2/0/5",
                "angle_state_address": "2/0/6",
                "travelling_time_down": 60,
                "travelling_time_up": 60,
            }
        },
        state_updater=False,
    )
    await knx.receive_response("2/0/4", (0,))
    await knx.receive_response("2/0/6", (0,))
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "Start cover movement",
                    "triggers": [
                        {"trigger": "event", "event_type": "start_cover_test"}
                    ],
                    "actions": [
                        {
                            "action": "cover.close_cover",
                            "target": {"entity_id": COVER_ENTITY_ID},
                        }
                    ],
                },
                {
                    "alias": "Observe tilt feedback",
                    "triggers": [
                        {
                            "trigger": "numeric_state",
                            "entity_id": COVER_ENTITY_ID,
                            "attribute": "current_tilt_position",
                            "below": 40,
                        }
                    ],
                    "actions": [{"event": "tilt_feedback_observed"}],
                },
            ]
        },
    )
    await hass.async_block_till_done()
    automations = async_capture_events(hass, "automation_triggered")
    hass.bus.async_fire("start_cover_test")
    await hass.async_block_till_done()
    await knx.assert_write("2/0/1", True)
    assert len(automations) == 1
    movement_context = automations[0].context
    assert hass.states.get(COVER_ENTITY_ID).context is movement_context

    user_context = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": COVER_ENTITY_ID, "tilt_position": 50},
        blocking=True,
        context=user_context,
    )
    await knx.assert_write("2/0/5", (128,))
    assert hass.states.get(COVER_ENTITY_ID).context is user_context
    freezer.tick(timedelta(seconds=elapsed))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    await knx.receive_write("2/0/6", (191,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).attributes["current_tilt_position"] == 25
    assert len(automations) == 2
    tilt_context = hass.states.get(COVER_ENTITY_ID).context
    tilt_automation_parent = automations[1].context.parent_id

    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert tilt_automation_parent == tilt_context.id
    assert (tilt_context is user_context) is recent
    assert tilt_context is not movement_context
    assert hass.states.get(COVER_ENTITY_ID).context is movement_context


@pytest.mark.parametrize(
    ("same_run", "elapsed", "preserved"),
    [
        pytest.param(True, 6, False, id="tilt-does-not-extend"),
        pytest.param(False, 4.5, True, id="tilt-does-not-shorten"),
    ],
)
async def test_cover_tilt_preserves_travel_deadline(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    same_run: bool,
    elapsed: float,
    preserved: bool,
) -> None:
    """The travel timer keeps the original service window after a tilt command."""
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": "2/0/1",
                "position_state_address": "2/0/4",
                "angle_address": "2/0/5",
                "travelling_time_down": 3,
            }
        },
        state_updater=False,
    )
    await knx.receive_response("2/0/4", (0,))
    movement = Context()
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": COVER_ENTITY_ID},
        context=movement,
        blocking=True,
    )
    await knx.assert_write("2/0/1", True)
    freezer.tick(timedelta(seconds=1.5))
    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": COVER_ENTITY_ID, "tilt_position": 50},
        context=movement if same_run else Context(),
        blocking=True,
    )
    await knx.assert_write("2/0/5", (128,))
    freezer.tick(timedelta(seconds=1.5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"

    freezer.tick(timedelta(seconds=elapsed - 3))
    await knx.receive_write("2/0/4", (250,), source="1.1.40")
    state = hass.states.get(COVER_ENTITY_ID)
    assert state.state == "open"
    assert (state.context is movement) is preserved


@pytest.mark.parametrize("stop_service", ["stop_cover", "stop_cover_tilt"])
async def test_cover_stop_replaces_tilt_feedback_cause(
    hass: HomeAssistant, knx: KNXTestKit, stop_service: str
) -> None:
    """A stop supersedes the angle command for subsequent feedback."""
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": "2/0/1",
                "stop_address": "2/0/2",
                "position_state_address": "2/0/4",
                "angle_address": "2/0/5",
                "angle_state_address": "2/0/6",
            }
        },
        state_updater=False,
    )
    await knx.receive_response("2/0/4", (0,))
    await knx.receive_response("2/0/6", (0,))
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": COVER_ENTITY_ID},
        blocking=True,
    )
    await knx.assert_write("2/0/1", True)
    tilt_context = Context()
    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": COVER_ENTITY_ID, "tilt_position": 50},
        blocking=True,
        context=tilt_context,
    )
    await knx.assert_write("2/0/5", (128,))
    stop_context = Context()
    await hass.services.async_call(
        "cover",
        stop_service,
        {"entity_id": COVER_ENTITY_ID},
        blocking=True,
        context=stop_context,
    )
    await knx.assert_write("2/0/2", True)
    await knx.receive_write("2/0/6", (191,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is stop_context


@pytest.mark.parametrize("elapsed", [0, 1.2])
@pytest.mark.parametrize("disconnect_after", [0, 10])
async def test_cover_feedback_after_reconnection(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
    elapsed: float,
    disconnect_after: int,
) -> None:
    """Availability changes must not replace an ongoing movement's cause."""
    freezer.tick(timedelta(seconds=disconnect_after))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    knx.xknx.connection_manager.connection_state_changed(
        XknxConnectionState.DISCONNECTED
    )
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == "unavailable"
    assert hass.states.get(COVER_ENTITY_ID).context is not moving_cover
    knx.xknx.connection_manager.connection_state_changed(
        XknxConnectionState.CONNECTED, XknxConnectionType.TUNNEL_TCP
    )
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == "closing"
    assert hass.states.get(COVER_ENTITY_ID).context is not moving_cover
    freezer.tick(timedelta(seconds=elapsed))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert hass.states.get(COVER_ENTITY_ID).context is moving_cover


@pytest.mark.usefixtures("moving_cover")
async def test_cover_timer_while_unavailable(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An offline timer leaves the wall switch cause for feedback after reconnect."""
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("2/0/3", (128,), source="1.1.23")
    assert hass.states.get(COVER_ENTITY_ID).state == "closing"
    assert not events

    knx.xknx.connection_manager.connection_state_changed(
        XknxConnectionState.DISCONNECTED
    )
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == "unavailable"
    freezer.tick(timedelta(seconds=1.1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == "unavailable"
    assert not events

    knx.xknx.connection_manager.connection_state_changed(
        XknxConnectionState.CONNECTED, XknxConnectionType.TUNNEL_TCP
    )
    await hass.async_block_till_done()
    assert hass.states.get(COVER_ENTITY_ID).state == "closing"
    assert not events
    await knx.receive_write("2/0/4", (128,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "open"
    assert len(events) == 1
    assert events[0].data["source"] == "1.1.23"
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context


async def test_cover_confirmed_end_shortens_recent_service_window(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
    moving_cover: Context,
) -> None:
    """A confirmed end also shortens an otherwise recent HA service cause."""
    freezer.tick(timedelta(seconds=1))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).context is moving_cover
    freezer.tick(timedelta(seconds=2))
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("2/0/4", (0,), source="1.1.40")
    assert len(events) == 1
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context
    assert events[0].data["source"] == "1.1.40"


async def test_cover_final_timer_after_confirmed_end(
    hass: HomeAssistant, knx: KNXTestKit, freezer: FrozenDateTimeFactory
) -> None:
    """A pending timer cannot reclaim feedback after the confirmed end."""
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
    await knx.receive_response("2/0/4", (245,))
    assert hass.states.get(COVER_ENTITY_ID).attributes["current_position"] == 4
    context = Context()
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": COVER_ENTITY_ID},
        blocking=True,
        context=context,
    )
    await knx.assert_write("2/0/1", True)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    for _ in range(2):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # The actuator confirms the 2.4-second movement before the next timer tick.
    freezer.tick(timedelta(seconds=0.45))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert hass.states.get(COVER_ENTITY_ID).context is context
    freezer.tick(timedelta(seconds=0.8))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert not events

    # Outside the one-second grace period, the actuator is a new cause.
    freezer.tick(timedelta(seconds=0.4))
    await knx.receive_write("2/0/4", (0,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "open"
    assert len(events) == 1
    assert events[0].data["source"] == "1.1.40"
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context

    # A new movement in the same automation run has its own feedback window.
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": COVER_ENTITY_ID},
        blocking=True,
        context=context,
    )
    await knx.assert_write("2/0/1", True)
    freezer.tick(timedelta(seconds=59))
    await knx.receive_write("2/0/4", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert hass.states.get(COVER_ENTITY_ID).context is context
    assert len(events) == 1
