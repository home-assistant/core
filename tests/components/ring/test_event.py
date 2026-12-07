"""The tests for the Ring event platform."""

from dataclasses import replace
from datetime import datetime
import time
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import snapshot_platform
from ring_doorbell import Ring, RingEvent
from ring_doorbell.const import KIND_DING, KIND_INTERCOM_UNLOCK
from ring_doorbell.listen import RingEventListener
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import DoorbellEventType, EventEntityStateAttribute
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .common import MockConfigEntry, setup_platform
from .device_mocks import FRONT_DOOR_DEVICE_ID, INGRESS_DEVICE_ID


async def test_states(
    hass: HomeAssistant,
    mock_ring_client: Mock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test states."""
    mock_config_entry.add_to_hass(hass)
    await setup_platform(hass, Platform.EVENT)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("device_id", "device_name", "alert_kind", "device_class", "event_type"),
    [
        pytest.param(
            FRONT_DOOR_DEVICE_ID,
            "front_door",
            "motion",
            "motion",
            "motion",
            id="front_door_motion",
        ),
        pytest.param(
            FRONT_DOOR_DEVICE_ID,
            "front_door",
            "ding",
            "doorbell",
            DoorbellEventType.RING,
            id="front_door_ding",
        ),
        pytest.param(
            INGRESS_DEVICE_ID,
            "ingress",
            "ding",
            "doorbell",
            DoorbellEventType.RING,
            id="ingress_ding",
        ),
        pytest.param(
            INGRESS_DEVICE_ID,
            "ingress",
            "intercom_unlock",
            "button",
            "intercom_unlock",
            id="ingress_unlock",
        ),
    ],
)
async def test_event(
    hass: HomeAssistant,
    mock_ring_client: Ring,
    mock_ring_event_listener_class: RingEventListener,
    freezer: FrozenDateTimeFactory,
    device_id: int,
    device_name: str,
    alert_kind: str,
    device_class: str,
    event_type: str,
) -> None:
    """Test the Ring event platforms."""

    await setup_platform(hass, Platform.EVENT)

    start_time_str = "2024-09-04T15:32:53.892+00:00"
    start_time = datetime.strptime(start_time_str, "%Y-%m-%dT%H:%M:%S.%f%z")
    freezer.move_to(start_time)
    listener = mock_ring_event_listener_class.return_value
    on_event_cb = listener.add_notification_callback.call_args.args[0]

    # Default state is unknown
    entity_id = f"event.{device_name}_{alert_kind}"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"
    assert state.attributes["device_class"] == device_class

    # A new alert sets to on
    event = RingEvent(
        1234546, device_id, "Foo", "Bar", time.time(), 180, kind=alert_kind, state=None
    )
    mock_ring_client.active_alerts.return_value = [event]
    on_event_cb(event)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == start_time_str
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == event_type

    freezer.tick()
    on_event_cb(replace(event, is_update=True))
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == start_time_str

    freezer.tick()
    on_event_cb(replace(event, id=event.id + 1, now=time.time()))
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == dt_util.utcnow().isoformat(timespec="milliseconds")


@pytest.mark.parametrize(
    ("first_kind", "second_kind"),
    [
        pytest.param(KIND_DING, KIND_INTERCOM_UNLOCK, id="ring_then_unlock"),
        pytest.param(KIND_INTERCOM_UNLOCK, KIND_DING, id="unlock_then_ring"),
    ],
)
async def test_intercom_events_do_not_replay_active_alerts(
    hass: HomeAssistant,
    mock_ring_client: Mock,
    mock_ring_event_listener_class: Mock,
    freezer: FrozenDateTimeFactory,
    first_kind: str,
    second_kind: str,
) -> None:
    """Test that only the entity for the received event fires."""
    await setup_platform(hass, Platform.EVENT)
    listener = mock_ring_event_listener_class.return_value
    on_event = listener.add_notification_callback.call_args.args[0]

    first_alert = RingEvent(
        1,
        INGRESS_DEVICE_ID,
        "ingress",
        "intercom_handset_audio",
        time.time(),
        180,
        first_kind,
        "active",
    )
    mock_ring_client.active_alerts.return_value = [first_alert]
    on_event(first_alert)

    first_entity_id = f"event.ingress_{first_kind}"
    first_state = hass.states.get(first_entity_id)
    assert first_state is not None
    assert first_state.state == dt_util.utcnow().isoformat(timespec="milliseconds")

    freezer.tick()
    second_alert = replace(first_alert, id=2, kind=second_kind, now=time.time())
    mock_ring_client.active_alerts.return_value = [first_alert, second_alert]
    on_event(second_alert)

    second_state = hass.states.get(f"event.ingress_{second_kind}")
    assert second_state is not None
    assert second_state.state == dt_util.utcnow().isoformat(timespec="milliseconds")
    current_first_state = hass.states.get(first_entity_id)
    assert current_first_state is not None
    assert current_first_state.state == first_state.state
