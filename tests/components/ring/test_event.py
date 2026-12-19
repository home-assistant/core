"""The tests for the Ring event platform."""

from dataclasses import replace
from datetime import datetime
import time
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from ring_doorbell import Ring, RingEvent
from ring_doorbell.listen import RingEventListener
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import DoorbellEventType, EventEntityStateAttribute
from homeassistant.components.ring.const import SCAN_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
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


@pytest.mark.usefixtures("mock_ring_client")
async def test_registration_recovery(
    hass: HomeAssistant,
    mock_ring_event_listener_class: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Event entities become available when registration recovers without a ding."""
    listener = mock_ring_event_listener_class.return_value
    listener.connected = False
    await setup_platform(hass, Platform.EVENT)
    entity_id = "event.front_door_ding"
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    listener.connected = True
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


async def test_disconnect_after_event_between_connection_checks(
    hass: HomeAssistant,
    mock_ring_client: Mock,
    mock_ring_event_listener_class: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A brief reconnect between checks cannot leave the event entity available."""
    listener = mock_ring_event_listener_class.return_value
    listener.connected = False
    await setup_platform(hass, Platform.EVENT)
    entity_id = "event.front_door_ding"
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    listener.connected = True
    event = RingEvent(
        1,
        FRONT_DOOR_DEVICE_ID,
        "Front Door",
        "doorbell",
        time.time(),
        180,
        kind="ding",
        state="ringing",
    )
    mock_ring_client.active_alerts.return_value = [event]
    listener.add_notification_callback.call_args.args[0](event)
    assert (
        hass.states.get(entity_id).attributes[EventEntityStateAttribute.EVENT_TYPE]
        == DoorbellEventType.RING
    )

    listener.connected = False
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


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


async def test_motion_event_details(
    hass: HomeAssistant,
    mock_ring_client: Mock,
    mock_ring_event_listener_class: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Enrich the current motion event without firing it twice."""
    await setup_platform(hass, Platform.EVENT)
    listener = mock_ring_event_listener_class.return_value
    on_event = listener.add_notification_callback.call_args.args[0]
    entity_id = "event.front_door_motion"
    event = RingEvent(
        1,
        FRONT_DOOR_DEVICE_ID,
        "Front Door",
        "doorbell",
        time.time(),
        180,
        kind="motion",
        state="active",
        detection_type="person",
    )
    mock_ring_client.active_alerts.return_value = [event]
    on_event(event)
    assert (original := hass.states.get(entity_id))
    assert original.attributes["detection_type"] == "person"

    freezer.tick(2)
    details = replace(
        event,
        is_update=True,
        detection_type=None,
        description="Person at the door",
        description_provider="ring",
    )
    mock_ring_client.active_alerts.return_value = [details]
    on_event(details)
    assert (enriched := hass.states.get(entity_id))
    assert enriched.state == original.state
    assert enriched.attributes["description"] == "Person at the door"
    assert enriched.attributes["description_provider"] == "ring"
    assert enriched.attributes["detection_type"] == "person"

    second = replace(event, id=2, now=time.time(), detection_type=None)
    mock_ring_client.active_alerts.return_value = [second]
    on_event(second)
    assert (current := hass.states.get(entity_id))
    assert current.state != original.state
    assert "description" not in current.attributes
    assert "detection_type" not in current.attributes

    mock_ring_client.active_alerts.return_value = [details]
    on_event(details)
    assert hass.states.get(entity_id) == current
