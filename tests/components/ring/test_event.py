"""The tests for the Ring event platform."""

from datetime import datetime, timedelta
import time
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import snapshot_platform
from ring_doorbell import Ring, RingEvent
from ring_doorbell.listen import RingEventListener
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import DoorbellEventType, EventEntityStateAttribute
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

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


async def test_event_not_replayed_on_unlock(
    hass: HomeAssistant,
    mock_ring_client: Ring,
    mock_ring_event_listener_class: RingEventListener,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a still-active ding is not re-emitted when an unlock arrives.

    Regression test for #197183: unlocking a Ring Intercom shortly after a
    bell press replayed the previous ding, because the listen coordinator
    re-indexes all active alerts on every event and notifies every entity
    of the device, so the ding entity re-triggered for the still-active
    alert.
    """
    await setup_platform(hass, Platform.EVENT)

    start_time_str = "2024-09-04T15:32:53.892+00:00"
    start_time = datetime.strptime(start_time_str, "%Y-%m-%dT%H:%M:%S.%f%z")
    freezer.move_to(start_time)
    listener = mock_ring_event_listener_class.return_value
    on_event_cb = listener.add_notification_callback.call_args.args[0]

    ding = RingEvent(
        1234546, INGRESS_DEVICE_ID, "Foo", "Bar", time.time(), 180,
        kind="ding", state=None,
    )
    mock_ring_client.active_alerts.return_value = [ding]
    on_event_cb(ding)
    ding_state = hass.states.get("event.ingress_ding")
    assert ding_state is not None
    assert ding_state.state == start_time_str
    assert (
        ding_state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == DoorbellEventType.RING
    )

    # Eleven seconds later the ding is still active (180 s expiry) and the
    # door is unlocked. Only the unlock event may fire.
    unlock_time = start_time + timedelta(seconds=11)
    freezer.move_to(unlock_time)
    unlock = RingEvent(
        1, INGRESS_DEVICE_ID, "Foo", "Bar", time.time(), 180,
        kind="intercom_unlock", state="unlock",
    )
    mock_ring_client.active_alerts.return_value = [ding, unlock]
    on_event_cb(unlock)
    unlock_state = hass.states.get("event.ingress_intercom_unlock")
    assert unlock_state is not None
    assert unlock_state.state == "2024-09-04T15:33:04.892+00:00"
    assert (
        unlock_state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == "intercom_unlock"
    )
    # The ding keeps its original timestamp: it was not replayed.
    assert hass.states.get("event.ingress_ding").state == start_time_str

    # A genuinely new ding still fires.
    second_ding_time = unlock_time + timedelta(seconds=11)
    freezer.move_to(second_ding_time)
    second_ding = RingEvent(
        1234547, INGRESS_DEVICE_ID, "Foo", "Bar", time.time(), 180,
        kind="ding", state=None,
    )
    mock_ring_client.active_alerts.return_value = [second_ding, unlock]
    on_event_cb(second_ding)
    assert (
        hass.states.get("event.ingress_ding").state
        == "2024-09-04T15:33:15.892+00:00"
    )
