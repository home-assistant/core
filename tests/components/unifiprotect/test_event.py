"""Test the UniFi Protect event platform."""

from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion
from uiprotect import EventChange, ProtectEvent, ProtectEventChannel
from uiprotect.data import (
    Camera,
    Event,
    EventType,
    Light,
    ModelType,
    Sensor,
    SmartDetectAudioType,
    SmartDetectObjectType,
    WSAction,
    WSSubscriptionMessage,
)
from uiprotect.data.public_devices import SensorFeatureCapability
from uiprotect.data.types import SensorAlarmType
from uiprotect.websocket import WebsocketState

from homeassistant.components.unifiprotect.const import (
    ATTR_EVENT_ID,
    ATTR_EVENT_SOURCE,
    ATTR_SMART_DETECT_TYPES,
    DEFAULT_ATTRIBUTION,
    DOMAIN,
    EVENT_TYPE_PACKAGE_DETECTED,
    VEHICLE_EVENT_DELAY_SECONDS,
)
from homeassistant.components.unifiprotect.event import (
    _MAX_TRACKED_EVENTS,
    EVENT_DESCRIPTIONS,
    SENSOR_EVENT_DESCRIPTIONS,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import Event as HAEvent, HomeAssistant, callback
from homeassistant.helpers.entity_registry import EntityRegistry
from homeassistant.helpers.event import async_track_state_change_event

from .utils import (
    MockUFPFixture,
    adopt_devices,
    assert_entity_counts,
    ids_from_device_description,
    init_entry,
    make_public_bootstrap,
    make_public_camera,
    make_public_sensor,
    public_device_ws_message,
    registered_keys,
    remove_entities,
    setup_public_camera,
    setup_public_sensor,
)


async def test_camera_remove(
    hass: HomeAssistant, ufp: MockUFPFixture, doorbell: Camera, unadopted_camera: Camera
) -> None:
    """Test removing and re-adding a camera device."""

    ufp.api.bootstrap.nvr.system_info.ustorage = None
    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    await remove_entities(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 0, 0)
    await adopt_devices(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)


async def test_doorbell_ring(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell ring event fired from the public events websocket."""

    # Ring is delivered over the public events websocket, which is only
    # subscribed once update_public() has primed the public bootstrap; the
    # entity's availability also requires the public camera to resolve.
    setup_public_camera(ufp)

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[0]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    ufp.events_msg(
        ProtectEvent(
            id="test_ring_event",
            type=EventType.RING,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_ring_event"

    # A non-ring event on the same camera must not fire the doorbell entity.
    ufp.events_msg(
        ProtectEvent(
            id="test_motion_event",
            type=EventType.MOTION,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now,
            end=None,
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()
    assert len(events) == 1

    # Updates are dispatched too, but the entity fires each event id only
    # once, so a repeat dispatch of the same ring event must be suppressed.
    ufp.events_msg(
        ProtectEvent(
            id="test_ring_event",
            type=EventType.RING,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
        ),
        EventChange.UPDATED,
    )
    await hass.async_block_till_done()
    assert len(events) == 1
    unsub()


@pytest.mark.parametrize(
    ("event_type", "overlapping_event_type"),
    [
        pytest.param(EventType.SMART_DETECT, EventType.SMART_DETECT_LINE, id="zone"),
        pytest.param(EventType.SMART_DETECT_LINE, EventType.SMART_DETECT, id="line"),
        pytest.param(
            EventType.SMART_DETECT_LOITER, EventType.SMART_DETECT, id="loiter"
        ),
    ],
)
async def test_package_detected(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    event_type: EventType,
    overlapping_event_type: EventType,
) -> None:
    """Test a package detection event fired from the public events websocket."""

    # Package detection is delivered over the public events websocket, which is
    # only subscribed once update_public() has primed the public bootstrap; the
    # entity's availability also requires the public camera to resolve.
    setup_public_camera(ufp)

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[4]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Package detection arrives on the public events websocket as a
    # smartDetectZone, smartDetectLine, or smartDetectLoiterZone detection
    # event with the package object type. Protect records it already-ended;
    # the event entity fires on the detection start.
    ufp.events_msg(
        ProtectEvent(
            id="test_package_event",
            type=event_type,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
            smart_detect_types=(SmartDetectObjectType.PACKAGE,),
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_package_event"
    assert state.attributes[ATTR_EVENT_SOURCE] == event_type.value
    assert state.attributes["event_type"] == EVENT_TYPE_PACKAGE_DETECTED

    # A non-package detection must not fire the package entity.
    ufp.events_msg(
        ProtectEvent(
            id="test_person_event",
            type=EventType.SMART_DETECT,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now,
            end=None,
            smart_detect_types=(SmartDetectObjectType.PERSON,),
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()
    assert len(events) == 1

    # Updates are dispatched too, but the entity fires each (event id, object
    # type, event source) once, so the same source must be suppressed.
    ufp.events_msg(
        ProtectEvent(
            id="test_package_event",
            type=event_type,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
            smart_detect_types=(SmartDetectObjectType.PACKAGE,),
        ),
        EventChange.UPDATED,
    )
    await hass.async_block_till_done()
    assert len(events) == 1

    # The same event and object can fire again for a distinct Protect source.
    ufp.events_msg(
        ProtectEvent(
            id="test_package_event",
            type=overlapping_event_type,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
            smart_detect_types=(SmartDetectObjectType.PACKAGE,),
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()
    assert len(events) == 2
    assert (
        events[-1].data["new_state"].attributes[ATTR_EVENT_SOURCE]
        == overlapping_event_type.value
    )

    # Subscriptions are keyed by device_id alone: an event still dispatches when
    # it carries no device_mac and the device is absent from the private
    # bootstrap, proving the public event path does not depend on it.
    ufp.api.bootstrap.id_lookup.pop(doorbell.id, None)
    ufp.events_msg(
        ProtectEvent(
            id="test_package_event_no_private_device",
            type=EventType.SMART_DETECT,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=None,
            start=fixed_now,
            end=fixed_now,
            smart_detect_types=(SmartDetectObjectType.PACKAGE,),
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()
    assert len(events) == 3
    assert events[2].data["new_state"].attributes[ATTR_EVENT_ID] == (
        "test_package_event_no_private_device"
    )

    # An event for a device without a matching subscription is dropped.
    ufp.events_msg(
        ProtectEvent(
            id="test_package_event_unknown",
            type=EventType.SMART_DETECT,
            channel=ProtectEventChannel.DETECTION,
            device_id="does-not-exist",
            device_mac=None,
            start=fixed_now,
            end=fixed_now,
            smart_detect_types=(SmartDetectObjectType.PACKAGE,),
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()
    assert len(events) == 3

    # A non-smart-detect event that happens to carry a matching object type is
    # routed by type, so it must not reach the smart-detect entity.
    ufp.events_msg(
        ProtectEvent(
            id="test_ring_with_package_types",
            type=EventType.RING,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now,
            end=fixed_now,
            smart_detect_types=(SmartDetectObjectType.PACKAGE,),
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()
    assert len(events) == 3

    unsub()


async def test_doorbell_nfc_scanned(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell NFC scanned event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[1]
    )

    ulp_id = "ulp_id"
    test_user_full_name = "Test User"
    test_nfc_id = "test_nfc_id"

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)
    event = Event(
        model=ModelType.EVENT,
        id="test_event_id",
        type=EventType.NFC_CARD_SCANNED,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={"nfc": {"nfc_id": test_nfc_id, "user_id": "test_user_id"}},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_nfc_card_scanned_event_id = "test_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_keyring = Mock()
    mock_keyring.registry_id = test_nfc_id
    mock_keyring.registry_type = "nfc"
    mock_keyring.ulp_user = ulp_id
    ufp.api.bootstrap.keyrings.add(mock_keyring)

    mock_ulp_user = Mock()
    mock_ulp_user.ulp_id = ulp_id
    mock_ulp_user.full_name = test_user_full_name
    mock_ulp_user.status = "ACTIVE"
    ufp.api.bootstrap.ulp_users.add(mock_ulp_user)

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_event_id"
    assert state.attributes["nfc_id"] == "test_nfc_id"
    assert state.attributes["full_name"] == test_user_full_name

    unsub()


async def test_doorbell_nfc_scanned_ulpusr_deactivated(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell NFC scanned event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[1]
    )

    ulp_id = "ulp_id"
    test_user_full_name = "Test User"
    test_nfc_id = "test_nfc_id"

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)
    event = Event(
        model=ModelType.EVENT,
        id="test_event_id",
        type=EventType.NFC_CARD_SCANNED,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={"nfc": {"nfc_id": test_nfc_id, "user_id": "test_user_id"}},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_nfc_card_scanned_event_id = "test_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_keyring = Mock()
    mock_keyring.registry_id = test_nfc_id
    mock_keyring.registry_type = "nfc"
    mock_keyring.ulp_user = ulp_id
    ufp.api.bootstrap.keyrings.add(mock_keyring)

    mock_ulp_user = Mock()
    mock_ulp_user.ulp_id = ulp_id
    mock_ulp_user.full_name = test_user_full_name
    mock_ulp_user.status = "DEACTIVATED"
    ufp.api.bootstrap.ulp_users.add(mock_ulp_user)

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_event_id"
    assert state.attributes["nfc_id"] == "test_nfc_id"
    assert state.attributes["full_name"] == "Test User"
    assert state.attributes["user_status"] == "DEACTIVATED"

    unsub()


async def test_doorbell_nfc_scanned_no_ulpusr(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell NFC scanned event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[1]
    )

    ulp_id = "ulp_id"
    test_nfc_id = "test_nfc_id"

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)
    event = Event(
        model=ModelType.EVENT,
        id="test_event_id",
        type=EventType.NFC_CARD_SCANNED,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={"nfc": {"nfc_id": test_nfc_id, "user_id": "test_user_id"}},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_nfc_card_scanned_event_id = "test_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_keyring = Mock()
    mock_keyring.registry_id = test_nfc_id
    mock_keyring.registry_type = "nfc"
    mock_keyring.ulp_user = ulp_id
    ufp.api.bootstrap.keyrings.add(mock_keyring)

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_event_id"
    assert state.attributes["nfc_id"] == "test_nfc_id"
    assert state.attributes["full_name"] == ""

    unsub()


async def test_doorbell_nfc_scanned_no_keyring(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell NFC scanned event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[1]
    )

    test_nfc_id = "test_nfc_id"

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)
    event = Event(
        model=ModelType.EVENT,
        id="test_event_id",
        type=EventType.NFC_CARD_SCANNED,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={"nfc": {"nfc_id": test_nfc_id, "user_id": "test_user_id"}},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_nfc_card_scanned_event_id = "test_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_event_id"
    assert state.attributes["nfc_id"] == "test_nfc_id"
    assert state.attributes["full_name"] == ""

    unsub()


async def test_doorbell_fingerprint_identified(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell fingerprint identified event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[2]
    )

    ulp_id = "ulp_id"
    test_user_full_name = "Test User"

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)
    event = Event(
        model=ModelType.EVENT,
        id="test_event_id",
        type=EventType.FINGERPRINT_IDENTIFIED,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={"fingerprint": {"ulp_id": ulp_id}},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_fingerprint_identified_event_id = "test_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_ulp_user = Mock()
    mock_ulp_user.ulp_id = ulp_id
    mock_ulp_user.full_name = test_user_full_name
    mock_ulp_user.status = "ACTIVE"
    ufp.api.bootstrap.ulp_users.add(mock_ulp_user)

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_event_id"
    assert state.attributes["ulp_id"] == ulp_id
    assert state.attributes["full_name"] == test_user_full_name

    unsub()


async def test_doorbell_fingerprint_identified_user_deactivated(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell fingerprint identified event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[2]
    )

    ulp_id = "ulp_id"
    test_user_full_name = "Test User"

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)
    event = Event(
        model=ModelType.EVENT,
        id="test_event_id",
        type=EventType.FINGERPRINT_IDENTIFIED,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={"fingerprint": {"ulp_id": ulp_id}},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_fingerprint_identified_event_id = "test_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_ulp_user = Mock()
    mock_ulp_user.ulp_id = ulp_id
    mock_ulp_user.full_name = test_user_full_name
    mock_ulp_user.status = "DEACTIVATED"
    ufp.api.bootstrap.ulp_users.add(mock_ulp_user)

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_event_id"
    assert state.attributes["ulp_id"] == ulp_id
    assert state.attributes["full_name"] == "Test User"
    assert state.attributes["user_status"] == "DEACTIVATED"

    unsub()


async def test_doorbell_fingerprint_identified_no_user(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell fingerprint identified event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[2]
    )

    ulp_id = "ulp_id"

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)
    event = Event(
        model=ModelType.EVENT,
        id="test_event_id",
        type=EventType.FINGERPRINT_IDENTIFIED,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={"fingerprint": {"ulp_id": ulp_id}},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_fingerprint_identified_event_id = "test_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_event_id"
    assert state.attributes["ulp_id"] == ulp_id
    assert state.attributes["full_name"] == ""

    unsub()


async def test_doorbell_fingerprint_not_identified(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Test a doorbell fingerprint identified event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[2]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)
    event = Event(
        model=ModelType.EVENT,
        id="test_event_id",
        type=EventType.FINGERPRINT_IDENTIFIED,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={"fingerprint": {}},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_fingerprint_identified_event_id = "test_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_event_id"
    assert state.attributes["ulp_id"] == ""

    unsub()


async def test_vehicle_detection_basic(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test basic vehicle detection event with thumbnails."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create event with vehicle thumbnail
    event = Event(
        model=ModelType.EVENT,
        id="test_vehicle_event_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 95,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_thumb_id",
                }
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_vehicle_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    # Wait for the timer
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should have received vehicle detection event
    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[EntityStateAttribute.ATTRIBUTION] == DEFAULT_ATTRIBUTION
    assert state.attributes[ATTR_EVENT_ID] == "test_vehicle_event_id"
    assert state.attributes["confidence"] == 95
    assert "clock_best_wall" in state.attributes
    assert "license_plate" not in state.attributes

    unsub()


async def test_vehicle_detection_with_lpr_ufp6(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test vehicle detection with license plate recognition (UFP 6.0+ format)."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create event with vehicle thumbnail and LPR in group.matched_name (UFP 6.0+)
    event = Event(
        model=ModelType.EVENT,
        id="test_lpr_event_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 98,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_thumb_id",
                    "group": {
                        "id": "lpr_group_1",
                        "matched_name": "ABC123",
                        "confidence": 95,
                    },
                    "attributes": {
                        "color": {"val": "blue", "confidence": 90},
                        "vehicle_type": {"val": "sedan", "confidence": 85},
                    },
                }
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_lpr_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    # Wait for the timer
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should have received vehicle detection event
    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == "test_lpr_event_id"
    assert state.attributes["confidence"] == 98
    assert state.attributes["license_plate"] == "ABC123"
    assert "attributes" in state.attributes
    assert state.attributes["attributes"]["color"]["val"] == "blue"
    assert state.attributes["attributes"]["vehicleType"]["val"] == "sedan"

    unsub()


async def test_vehicle_detection_with_lpr_legacy(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test vehicle detection with license plate recognition (legacy format)."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create event with vehicle thumbnail and LPR in name field (legacy)
    event = Event(
        model=ModelType.EVENT,
        id="test_lpr_legacy_event_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 92,
                    "clock_best_wall": fixed_now,
                    "name": "XYZ789",
                    "cropped_id": "test_thumb_id",
                }
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_lpr_legacy_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    # Wait for the timer
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should have received vehicle detection event
    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == "test_lpr_legacy_event_id"
    assert state.attributes["confidence"] == 92
    assert state.attributes["license_plate"] == "XYZ789"

    unsub()


async def test_vehicle_detection_multiple_thumbnails(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test vehicle detection with multiple thumbnails - should pick best LPR."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create event with multiple vehicle thumbnails
    # best should be highest confidence LPR
    event = Event(
        model=ModelType.EVENT,
        id="test_multi_thumbnail_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 70,
                    "clock_best_wall": fixed_now - timedelta(seconds=2),
                    "cropped_id": "test_thumb_id",
                },
                {
                    "type": "vehicle",
                    "confidence": 85,
                    "clock_best_wall": fixed_now - timedelta(seconds=1),
                    "cropped_id": "test_thumb_id_2",
                    "group": {
                        "id": "lpr_group_2",
                        "matched_name": "LOW_CONF",
                        "confidence": 85,
                    },
                },
                {
                    "type": "vehicle",
                    "confidence": 99,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_thumb_id_3",
                    "group": {
                        "id": "lpr_group_3",
                        "matched_name": "BEST_LPR",
                        "confidence": 99,
                    },
                },
                {
                    "type": "person",  # Should be ignored
                    "confidence": 100,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_thumb_id_person",
                },
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_multi_thumbnail_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    # Wait for the timer
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should have received vehicle detection event with highest confidence LPR
    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == "test_multi_thumbnail_id"
    assert state.attributes["confidence"] == 99
    assert state.attributes["license_plate"] == "BEST_LPR"

    unsub()


async def test_vehicle_detection_no_thumbnails(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test vehicle detection event without thumbnails - should not fire."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create event without detected_thumbnails
    event = Event(
        model=ModelType.EVENT,
        id="test_no_thumbnails_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={},
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_no_thumbnails_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    # Wait for the timer to expire
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should NOT have received any events (no vehicle thumbnails)
    assert len(events) == 0

    unsub()


async def test_vehicle_detection_timer_reset_on_new_thumbnail(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that timer resets when new thumbnails arrive for same event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create event with one thumbnail
    event = Event(
        model=ModelType.EVENT,
        id="test_timer_reset_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 80,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_thumb_id_1",
                }
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_timer_reset_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    # Wait briefly (timer hasn't expired yet)
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS / 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # No event yet (timer hasn't expired)
    assert len(events) == 0

    # Update with better thumbnail - should reset timer
    event.metadata = {
        "detected_thumbnails": [
            {
                "type": "vehicle",
                "confidence": 80,
                "clock_best_wall": fixed_now,
                "cropped_id": "test_thumb_id_1",
            },
            {
                "type": "vehicle",
                "confidence": 95,
                "clock_best_wall": fixed_now + timedelta(seconds=1),
                "cropped_id": "test_thumb_id_2",
                "group": {
                    "id": "lpr_group_4",
                    "matched_name": "BETTER_LPR",
                    "confidence": 95,
                },
            },
        ]
    }

    ufp.api.bootstrap.events = {event.id: event}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)
    await hass.async_block_till_done()

    # Still no event (timer extended)
    assert len(events) == 0

    # Wait for timer to expire
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Now should have the event with the better LPR
    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes["confidence"] == 95
    assert state.attributes["license_plate"] == "BETTER_LPR"

    unsub()


async def test_vehicle_detection_new_event_cancels_timer(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that new event cancels timer for previous event."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create first event
    event1 = Event(
        model=ModelType.EVENT,
        id="test_event_1",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=5),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 80,
                    "clock_best_wall": fixed_now - timedelta(seconds=4),
                    "cropped_id": "test_thumb_id",
                    "group": {
                        "id": "lpr_group_5",
                        "matched_name": "FIRST",
                        "confidence": 80,
                    },
                }
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_event_1"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event1.id: event1}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event1
    ufp.ws_msg(mock_msg)
    await hass.async_block_till_done()

    # Wait briefly (timer hasn't expired yet)
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS / 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # No event yet
    assert len(events) == 0

    # Send new event - should fire first event immediately
    event2 = Event(
        model=ModelType.EVENT,
        id="test_event_2",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 95,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_thumb_id",
                    "group": {
                        "id": "lpr_group_6",
                        "matched_name": "SECOND",
                        "confidence": 95,
                    },
                }
            ]
        },
    )

    new_camera.last_smart_detect_event_id = "test_event_2"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event2.id: event2}

    mock_msg.new_obj = event2
    ufp.ws_msg(mock_msg)
    await hass.async_block_till_done()

    # Wait for second event's timer
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should have two events - first fired immediately when second arrived
    assert len(events) == 2
    # First event fired immediately when second event arrived
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == "test_event_1"
    assert state.attributes["license_plate"] == "FIRST"
    # Second event fired after timer
    state = events[1].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == "test_event_2"
    assert state.attributes["license_plate"] == "SECOND"

    unsub()


def _vehicle_event(
    ufp: MockUFPFixture,
    camera_id: str,
    *,
    event_id: str,
    event_type: EventType,
    start: datetime,
) -> Event:
    """Build an open vehicle event without thumbnails, as Protect starts one."""
    return Event(
        model=ModelType.EVENT,
        id=event_id,
        type=event_type,
        start=start,
        end=None,
        score=100,
        smart_detect_types=[
            SmartDetectObjectType.LICENSE_PLATE,
            SmartDetectObjectType.VEHICLE,
        ],
        smart_detect_event_ids=[],
        camera_id=camera_id,
        api=ufp.api,
        metadata={"detected_thumbnails": []},
    )


def _process_vehicle_event(ufp: MockUFPFixture, event: Event) -> None:
    """Apply event to the bootstrap like a websocket frame and signal it."""
    ufp.api.bootstrap.process_event(event)
    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)


@pytest.mark.parametrize(
    ("end_order", "expected_event_id"),
    [
        pytest.param(("zone_event", "line_event"), "line_event", id="zone_ends_first"),
        pytest.param(("line_event", "zone_event"), "zone_event", id="line_ends_first"),
    ],
)
async def test_vehicle_detection_line_crossing_in_zone(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    end_order: tuple[str, str],
    expected_event_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A vehicle crossing a line inside a zone fires once with its plate."""
    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )
    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    zone = _vehicle_event(
        ufp,
        doorbell.id,
        event_id="zone_event",
        event_type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=15),
    )
    line = _vehicle_event(
        ufp,
        doorbell.id,
        event_id="line_event",
        event_type=EventType.SMART_DETECT_LINE,
        start=fixed_now - timedelta(seconds=10),
    )
    protect_events = {zone.id: zone, line.id: line}
    for protect_event in (zone, line):
        _process_vehicle_event(ufp, protect_event)

    for event_id in end_order:
        protect_events[event_id].update_from_dict({"end": fixed_now})
        _process_vehicle_event(ufp, protect_events[event_id])

    # Protect writes the thumbnails only once an event has ended.
    for protect_event in (zone, line):
        protect_event.update_from_dict(
            {
                "metadata": {
                    "detected_thumbnails": [
                        {
                            "type": "vehicle",
                            "confidence": 90,
                            "clock_best_wall": fixed_now,
                            "cropped_id": f"{protect_event.id}_thumb",
                            "name": "7ABC123",
                        }
                    ]
                }
            }
        )
        _process_vehicle_event(ufp, protect_event)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == expected_event_id
    assert state.attributes["license_plate"] == "7ABC123"

    unsub()


async def test_vehicle_detection_timer_cleanup_on_remove(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that pending timer is cancelled when entity is removed."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    # Create event with vehicle thumbnail
    event = Event(
        model=ModelType.EVENT,
        id="test_cleanup_event_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 90,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_cleanup_thumb_id",
                }
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_cleanup_event_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    await hass.async_block_till_done()

    # Timer is now pending - remove the entity before it fires
    await remove_entities(hass, ufp, [doorbell])
    await hass.async_block_till_done()

    # Wait past when timer would have fired
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Entity should be gone and no event should have fired
    state = hass.states.get(entity_id)
    assert state is None


async def test_vehicle_detection_refire_on_lpr_data(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that event refires when LPR data arrives after initial detection."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create event with vehicle thumbnail but NO LPR data
    event = Event(
        model=ModelType.EVENT,
        id="test_refire_lpr_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 85,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_thumb_id",
                }
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_refire_lpr_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    # Wait for the timer to expire - first event should fire without LPR
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should have received first event without LPR
    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == "test_refire_lpr_id"
    assert state.attributes["confidence"] == 85
    assert "license_plate" not in state.attributes

    # Now LPR data arrives for the same event
    event.metadata = {
        "detected_thumbnails": [
            {
                "type": "vehicle",
                "confidence": 85,
                "clock_best_wall": fixed_now,
                "cropped_id": "test_thumb_id",
            },
            {
                "type": "vehicle",
                "confidence": 95,
                "clock_best_wall": fixed_now + timedelta(seconds=1),
                "cropped_id": "test_thumb_id_lpr",
                "group": {
                    "id": "lpr_group",
                    "matched_name": "ABC123",
                    "confidence": 95,
                },
            },
        ]
    }

    ufp.api.bootstrap.events = {event.id: event}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    # Wait for the new timer to expire
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should have received second event WITH LPR data
    assert len(events) == 2
    state = events[1].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == "test_refire_lpr_id"
    assert state.attributes["confidence"] == 95
    assert state.attributes["license_plate"] == "ABC123"

    unsub()


async def test_vehicle_detection_no_refire_same_data(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that event does NOT refire when same data arrives again."""

    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    assert_entity_counts(hass, Platform.EVENT, 7, 7)
    events: list[HAEvent] = []

    @callback
    def _capture_event(event: HAEvent) -> None:
        events.append(event)

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[3]
    )

    unsub = async_track_state_change_event(hass, entity_id, _capture_event)

    # Create event with vehicle thumbnail
    event = Event(
        model=ModelType.EVENT,
        id="test_no_refire_id",
        type=EventType.SMART_DETECT,
        start=fixed_now - timedelta(seconds=1),
        end=None,
        score=100,
        smart_detect_types=[],
        smart_detect_event_ids=[],
        camera_id=doorbell.id,
        api=ufp.api,
        metadata={
            "detected_thumbnails": [
                {
                    "type": "vehicle",
                    "confidence": 90,
                    "clock_best_wall": fixed_now,
                    "cropped_id": "test_thumb_id",
                    "group": {
                        "id": "lpr_group",
                        "matched_name": "XYZ789",
                        "confidence": 90,
                    },
                }
            ]
        },
    )

    new_camera = doorbell.model_copy()
    new_camera.last_smart_detect_event_id = "test_no_refire_id"
    ufp.api.bootstrap.cameras = {new_camera.id: new_camera}
    ufp.api.bootstrap.events = {event.id: event}

    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = event
    ufp.ws_msg(mock_msg)

    # Wait for the timer to expire
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should have received one event
    assert len(events) == 1
    state = events[0].data["new_state"]
    assert state
    assert state.attributes[ATTR_EVENT_ID] == "test_no_refire_id"
    assert state.attributes["license_plate"] == "XYZ789"

    # Send the same event again with identical data
    ufp.ws_msg(mock_msg)
    freezer.tick(timedelta(seconds=VEHICLE_EVENT_DELAY_SECONDS * 2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Should NOT have received another event (same data)
    assert len(events) == 1

    unsub()


async def test_motion_detection_event(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """The motion event entity fires from the public events websocket."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "motion_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    motion_event = ProtectEvent(
        id="motion-1",
        type=EventType.MOTION,
        channel=ProtectEventChannel.DETECTION,
        device_id=doorbell.id,
        device_mac=doorbell.mac,
        start=fixed_now - timedelta(seconds=1),
        end=fixed_now,
    )
    ufp.events_msg(
        motion_event,
        EventChange.STARTED,
    )
    ufp.events_msg(motion_event, EventChange.UPDATED)
    await hass.async_block_till_done()
    unsub()

    assert len(events) == 1
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["event_type"] == "motion"
    assert state.attributes[ATTR_EVENT_ID] == "motion-1"
    assert ATTR_EVENT_SOURCE not in state.attributes


@pytest.mark.parametrize(
    "event_type",
    [
        pytest.param(EventType.SMART_DETECT, id="zone"),
        pytest.param(EventType.SMART_DETECT_LINE, id="line"),
        pytest.param(EventType.SMART_DETECT_LOITER, id="loiter"),
    ],
)
async def test_smart_detection_event(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    event_type: EventType,
) -> None:
    """The smart-detection event entity fires per object type with the full type set.

    smartDetectZone, smartDetectLine, and smartDetectLoiterZone events all carry
    smart detections, so a standalone line-crossing or loitering event must fire
    the entity too.
    """
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "smart_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    ufp.events_msg(
        ProtectEvent(
            id="smart-1",
            type=event_type,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
            smart_detect_types=(
                SmartDetectObjectType.PERSON,
                SmartDetectObjectType.VEHICLE,
            ),
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()
    unsub()

    # One fire per surfaced type, each carrying the full co-detected set.
    states = [event.data["new_state"] for event in events]
    assert [state.attributes["event_type"] for state in states] == [
        "person",
        "vehicle",
    ]
    assert [state.attributes[ATTR_EVENT_ID] for state in states] == ["smart-1"] * 2
    assert [state.attributes[ATTR_EVENT_SOURCE] for state in states] == [
        event_type.value
    ] * 2
    assert [state.attributes[ATTR_SMART_DETECT_TYPES] for state in states] == [
        ["person", "vehicle"]
    ] * 2


async def test_smart_detection_event_dedup_by_source(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """The same object and event id fire once for each raw Protect event source."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "smart_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    common = {
        "id": "smart-1",
        "channel": ProtectEventChannel.DETECTION,
        "device_id": doorbell.id,
        "device_mac": doorbell.mac,
        "start": fixed_now - timedelta(seconds=1),
        "end": fixed_now,
        "smart_detect_types": (SmartDetectObjectType.PERSON,),
    }
    for event_type, change in (
        (EventType.SMART_DETECT, EventChange.STARTED),
        (EventType.SMART_DETECT_LINE, EventChange.STARTED),
        (EventType.SMART_DETECT_LINE, EventChange.UPDATED),
        (EventType.SMART_DETECT_LOITER, EventChange.STARTED),
    ):
        ufp.events_msg(ProtectEvent(type=event_type, **common), change)
    await hass.async_block_till_done()
    unsub()

    states = [event.data["new_state"] for event in events]
    assert [state.attributes[ATTR_EVENT_SOURCE] for state in states] == [
        EventType.SMART_DETECT.value,
        EventType.SMART_DETECT_LINE.value,
        EventType.SMART_DETECT_LOITER.value,
    ]
    assert [state.attributes["event_type"] for state in states] == ["person"] * 3
    assert [state.attributes[ATTR_EVENT_ID] for state in states] == ["smart-1"] * 3


async def test_smart_detection_event_late_type(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """A late object type fires once without refiring an earlier type."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "smart_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    base = {
        "id": "smart-late",
        "type": EventType.SMART_DETECT_LINE,
        "channel": ProtectEventChannel.DETECTION,
        "device_id": doorbell.id,
        "device_mac": doorbell.mac,
        "start": fixed_now - timedelta(seconds=1),
    }
    ufp.events_msg(
        ProtectEvent(
            **base,
            end=None,
            smart_detect_types=(SmartDetectObjectType.PERSON,),
        ),
        EventChange.STARTED,
    )
    for end in (None, fixed_now):
        ufp.events_msg(
            ProtectEvent(
                **base,
                end=end,
                smart_detect_types=(
                    SmartDetectObjectType.PERSON,
                    SmartDetectObjectType.VEHICLE,
                ),
            ),
            EventChange.UPDATED,
        )
    await hass.async_block_till_done()
    unsub()

    states = [event.data["new_state"] for event in events]
    assert [state.attributes["event_type"] for state in states] == [
        "person",
        "vehicle",
    ]
    assert [state.attributes[ATTR_EVENT_SOURCE] for state in states] == [
        EventType.SMART_DETECT_LINE.value
    ] * 2
    assert states[0].attributes[ATTR_SMART_DETECT_TYPES] == ["person"]
    assert states[1].attributes[ATTR_SMART_DETECT_TYPES] == ["person", "vehicle"]


async def test_sound_detection_event(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """The sound-detection event entity fires for audio types (slugged event type)."""
    doorbell.feature_flags.smart_detect_audio_types = [SmartDetectAudioType.SMOKE]
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "sound_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    ufp.events_msg(
        ProtectEvent(
            id="audio-1",
            type=EventType.SMART_AUDIO_DETECT,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
            smart_detect_types=(SmartDetectObjectType.SMOKE,),
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["event_type"] == "smoke"
    assert state.attributes[ATTR_EVENT_ID] == "audio-1"
    assert ATTR_EVENT_SOURCE not in state.attributes


async def test_sound_detection_event_late_type(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Audio types arrive on a later update, not at start; fire once when they appear."""
    doorbell.feature_flags.smart_detect_audio_types = [SmartDetectAudioType.SMOKE]
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "sound_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    base = {
        "id": "audio-1",
        "type": EventType.SMART_AUDIO_DETECT,
        "channel": ProtectEventChannel.DETECTION,
        "device_id": doorbell.id,
        "device_mac": doorbell.mac,
        "start": fixed_now - timedelta(seconds=1),
    }
    # Start carries no type yet -> nothing fires.
    ufp.events_msg(
        ProtectEvent(**base, end=None, smart_detect_types=()), EventChange.STARTED
    )
    await hass.async_block_till_done()
    assert events == []

    # The type appears on a later update -> fires once.
    ufp.events_msg(
        ProtectEvent(
            **base, end=None, smart_detect_types=(SmartDetectObjectType.SMOKE,)
        ),
        EventChange.UPDATED,
    )
    await hass.async_block_till_done()

    # A further update for the same type is deduped (no re-fire).
    ufp.events_msg(
        ProtectEvent(
            **base, end=fixed_now, smart_detect_types=(SmartDetectObjectType.SMOKE,)
        ),
        EventChange.UPDATED,
    )
    await hass.async_block_till_done()
    unsub()

    fired = [event.data["new_state"].attributes["event_type"] for event in events]
    assert fired == ["smoke"]


async def test_sound_detection_absent_without_audio_types(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    entity_registry: EntityRegistry,
) -> None:
    """Object smart-detect without audio support creates no sound-detection entity."""
    doorbell.feature_flags.smart_detect_audio_types = []
    await init_entry(hass, ufp, [doorbell])

    smart = next(d for d in EVENT_DESCRIPTIONS if d.key == "smart_detection")
    sound = next(d for d in EVENT_DESCRIPTIONS if d.key == "sound_detection")
    _, smart_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, smart
    )
    _, sound_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, sound
    )

    # object detection stays, audio (sound) detection is gated out
    assert entity_registry.async_get(smart_id) is not None
    assert entity_registry.async_get(sound_id) is None


async def test_detection_event_removed_change_ignored(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """A REMOVED (eviction) change does not fire a detection event."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "smart_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    ufp.events_msg(
        ProtectEvent(
            id="ev-removed",
            type=EventType.SMART_DETECT,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
            smart_detect_types=(SmartDetectObjectType.PERSON,),
        ),
        EventChange.REMOVED,
    )
    await hass.async_block_till_done()
    unsub()

    assert events == []


def _send_private_camera(ufp: MockUFPFixture, camera: Camera) -> None:
    ufp.api.bootstrap.cameras = {camera.id: camera}
    mock_msg = Mock()
    mock_msg.changed_data = {}
    mock_msg.new_obj = camera
    ufp.ws_msg(mock_msg)


def _send_public_camera(ufp: MockUFPFixture, camera: Camera) -> None:
    assert ufp.devices_ws_subscription is not None
    ufp.devices_ws_subscription(public_device_ws_message(make_public_camera(camera)))


@pytest.mark.parametrize(
    ("learns_first", "learns_last"),
    [
        pytest.param(_send_private_camera, _send_public_camera, id="private_first"),
        pytest.param(_send_public_camera, _send_private_camera, id="public_first"),
    ],
)
async def test_doorbell_ring_follows_readopted_camera(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
    learns_first: Callable[[MockUFPFixture, Camera], None],
    learns_last: Callable[[MockUFPFixture, Camera], None],
) -> None:
    """Hybrid ring events follow a camera re-adopted under a new id."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[0]
    )
    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    def _ring(event_id: str, device_id: str) -> None:
        ufp.events_msg(
            ProtectEvent(
                id=event_id,
                type=EventType.RING,
                channel=ProtectEventChannel.DETECTION,
                device_id=device_id,
                device_mac=doorbell.mac,
                start=fixed_now - timedelta(seconds=1),
                end=fixed_now,
            ),
            EventChange.STARTED,
        )

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    readopted = doorbell.model_copy(update={"id": "readopted-doorbell"})

    # Only one side knows the new id yet.
    learns_first(ufp, readopted)
    await hass.async_block_till_done()
    _ring("ring-1", readopted.id)
    await hass.async_block_till_done()

    # Once both do, the old id is dropped.
    learns_last(ufp, readopted)
    await hass.async_block_till_done()
    _ring("ring-2", readopted.id)
    _ring("ring-3", doorbell.id)
    await hass.async_block_till_done()
    unsub()

    assert [event.data["new_state"].attributes[ATTR_EVENT_ID] for event in events] == [
        "ring-1",
        "ring-2",
    ]


async def test_doorbell_ring_dedup_across_dispatches(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """A ring fires once even though start, update and end are all dispatched."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[0]
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    base = {
        "id": "ring-1",
        "type": EventType.RING,
        "channel": ProtectEventChannel.DETECTION,
        "device_id": doorbell.id,
        "device_mac": doorbell.mac,
        "start": fixed_now - timedelta(seconds=1),
    }
    for change, end in (
        (EventChange.STARTED, None),
        (EventChange.UPDATED, None),
        (EventChange.ENDED, fixed_now),
    ):
        ufp.events_msg(ProtectEvent(**base, end=end), change)
        await hass.async_block_till_done()
    unsub()

    assert len(events) == 1


def test_event_types_have_translations() -> None:
    """Every detection and sensor event type has a strings.json state label.

    Guards against a uiprotect enum addition slugging into ``event_types`` (and
    firing) without a matching translation label.
    """
    strings = json.loads(
        (
            Path(__file__).parents[3]
            / "homeassistant/components/unifiprotect/strings.json"
        ).read_text()
    )
    event_states = strings["entity"]["event"]
    event_types = {
        description.key: description.event_types or ()
        for description in EVENT_DESCRIPTIONS
        if description.key in ("motion_detection", "smart_detection", "sound_detection")
    } | {
        description.key: description.event_types or ()
        for description in SENSOR_EVENT_DESCRIPTIONS
    }
    for key, types in event_types.items():
        labels = event_states[key]["state_attributes"]["event_type"]["state"]
        missing = [t for t in types if t not in labels]
        assert not missing, f"{key} missing event_type labels: {missing}"


async def test_smart_detection_event_interleaved_dedup(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Two overlapping same-source event ids remain independently deduplicated."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "smart_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    common = {
        "type": EventType.SMART_DETECT,
        "channel": ProtectEventChannel.DETECTION,
        "device_id": doorbell.id,
        "device_mac": doorbell.mac,
        "start": fixed_now - timedelta(seconds=1),
        "end": None,
    }
    # Event A and B overlap; A re-dispatches after B started.
    ufp.events_msg(
        ProtectEvent(
            id="evt-a", smart_detect_types=(SmartDetectObjectType.PERSON,), **common
        ),
        EventChange.STARTED,
    )
    ufp.events_msg(
        ProtectEvent(
            id="evt-b", smart_detect_types=(SmartDetectObjectType.PERSON,), **common
        ),
        EventChange.STARTED,
    )
    ufp.events_msg(
        ProtectEvent(
            id="evt-a", smart_detect_types=(SmartDetectObjectType.PERSON,), **common
        ),
        EventChange.UPDATED,
    )
    await hass.async_block_till_done()
    unsub()

    states = [event.data["new_state"] for event in events]
    assert [state.attributes[ATTR_EVENT_ID] for state in states] == [
        "evt-a",
        "evt-b",
    ]
    assert [state.attributes["event_type"] for state in states] == ["person"] * 2
    assert [state.attributes[ATTR_EVENT_SOURCE] for state in states] == [
        EventType.SMART_DETECT.value
    ] * 2


async def test_detection_event_dedup_is_bounded(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """The fire-dedup tracker is bounded; distinct events keep firing."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "motion_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    for index in range(20):
        ufp.events_msg(
            ProtectEvent(
                id=f"motion-{index}",
                type=EventType.MOTION,
                channel=ProtectEventChannel.DETECTION,
                device_id=doorbell.id,
                device_mac=doorbell.mac,
                start=fixed_now - timedelta(seconds=1),
                end=fixed_now,
            ),
            EventChange.STARTED,
        )
    await hass.async_block_till_done()
    unsub()

    assert len(events) == 20


async def test_detection_event_dedup_evicts_oldest(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Exceeding the dedup cap evicts the oldest event id, letting it refire.

    An unbounded tracker would also pass ``test_detection_event_dedup_is_bounded``
    (it only sends distinct ids), so this replays an id that should have aged out.
    """
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    description = next(d for d in EVENT_DESCRIPTIONS if d.key == "motion_detection")
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, description
    )

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)

    def _send(index: int) -> None:
        ufp.events_msg(
            ProtectEvent(
                id=f"motion-{index}",
                type=EventType.MOTION,
                channel=ProtectEventChannel.DETECTION,
                device_id=doorbell.id,
                device_mac=doorbell.mac,
                start=fixed_now - timedelta(seconds=1),
                end=fixed_now,
            ),
            EventChange.STARTED,
        )

    # A (cap + 1)th distinct id evicts the oldest tracked id ("motion-0").
    for index in range(_MAX_TRACKED_EVENTS + 1):
        _send(index)
    await hass.async_block_till_done()
    assert len(events) == _MAX_TRACKED_EVENTS + 1

    # Replaying the evicted id fires again; a bug that never evicts would dedup it.
    _send(0)
    await hass.async_block_till_done()
    unsub()

    assert len(events) == _MAX_TRACKED_EVENTS + 2


async def test_ring_not_fired_again_when_stale_events_end(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Rings the library ends later as stale do not fire a second time."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[0]
    )
    events: list[HAEvent] = []
    unsub = async_track_state_change_event(hass, entity_id, events.append)

    def _send_all(end: datetime | None, change: EventChange) -> None:
        for index in range(20):
            ufp.events_msg(
                ProtectEvent(
                    id=f"ring-{index}",
                    type=EventType.RING,
                    channel=ProtectEventChannel.DETECTION,
                    device_id=doorbell.id,
                    device_mac=doorbell.mac,
                    start=fixed_now,
                    end=end,
                ),
                change,
            )

    _send_all(None, EventChange.STARTED)
    await hass.async_block_till_done()
    assert len(events) == 20

    _send_all(fixed_now + timedelta(minutes=30), EventChange.ENDED)
    await hass.async_block_till_done()
    unsub()

    assert len(events) == 20


async def test_event_entities_unavailable_on_events_ws_disconnect(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
) -> None:
    """Public event entities follow the events websocket they fire from."""
    setup_public_camera(ufp)
    await init_entry(hass, ufp, [doorbell, unadopted_camera])

    ring = next(d for d in EVENT_DESCRIPTIONS if d.key == "doorbell")
    _, ring_id = await ids_from_device_description(hass, Platform.EVENT, doorbell, ring)
    motion = next(d for d in EVENT_DESCRIPTIONS if d.key == "motion_detection")
    _, motion_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, motion
    )
    assert hass.states.get(ring_id).state != STATE_UNAVAILABLE
    assert hass.states.get(motion_id).state != STATE_UNAVAILABLE

    assert ufp.events_ws_state_subscription is not None
    ufp.events_ws_state_subscription(WebsocketState.DISCONNECTED)
    await hass.async_block_till_done()

    assert hass.states.get(ring_id).state == STATE_UNAVAILABLE
    assert hass.states.get(motion_id).state == STATE_UNAVAILABLE

    ufp.events_ws_state_subscription(WebsocketState.CONNECTED)
    await hass.async_block_till_done()

    assert hass.states.get(ring_id).state != STATE_UNAVAILABLE
    assert hass.states.get(motion_id).state != STATE_UNAVAILABLE


async def test_smart_detection_events_need_advertised_types(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    doorbell: Camera,
) -> None:
    """A camera advertising no smart detection types gets no smart detection events."""
    doorbell.feature_flags.has_smart_detect = True
    doorbell.feature_flags.smart_detect_types = []

    await init_entry(hass, ufp, [doorbell])

    keys = registered_keys(entity_registry, Platform.EVENT, doorbell.mac)
    assert "motion_detection" in keys
    assert not keys & {"smart_detection", "package"}


@pytest.mark.parametrize(
    ("object_types", "audio_types", "expected"),
    [
        pytest.param(
            [SmartDetectObjectType.PERSON, SmartDetectObjectType.PACKAGE],
            [SmartDetectAudioType.SMOKE],
            {"motion_detection", "smart_detection", "sound_detection", "package"},
            id="all",
        ),
        pytest.param([], [], {"motion_detection"}, id="motion_only"),
    ],
)
async def test_public_only_event_entities(
    entity_registry: EntityRegistry,
    doorbell: Camera,
    ufp_public_only: MockUFPFixture,
    setup_public_only: Callable[[], Coroutine[Any, Any, None]],
    object_types: list[SmartDetectObjectType],
    audio_types: list[SmartDetectAudioType],
    expected: set[str],
) -> None:
    """A public-only entry builds the event entities fed by the public events WS.

    The ring event needs the private ``is_doorbell`` flag, which the public
    camera does not carry.
    """
    doorbell.feature_flags.smart_detect_types = object_types
    doorbell.feature_flags.smart_detect_audio_types = audio_types
    public = make_public_camera(doorbell)
    public.rtsps_streams = None
    ufp_public_only.api.public_bootstrap.cameras[doorbell.id] = public

    await setup_public_only()

    assert registered_keys(entity_registry, Platform.EVENT, doorbell.mac) == expected


async def test_public_only_skips_private_event_classes(
    entity_registry: EntityRegistry,
    doorbell: Camera,
    ufp_public_only: MockUFPFixture,
    setup_public_only: Callable[[], Coroutine[Any, Any, None]],
) -> None:
    """Event classes reading the private bootstrap stay off even if the flag matches."""
    public = make_public_camera(doorbell)
    public.rtsps_streams = None
    public.feature_flags.has_smart_detect = True
    ufp_public_only.api.public_bootstrap.cameras[doorbell.id] = public

    await setup_public_only()

    assert "vehicle" not in registered_keys(
        entity_registry, Platform.EVENT, doorbell.mac
    )


async def test_public_only_event_fires(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    doorbell: Camera,
    ufp_public_only: MockUFPFixture,
    setup_public_only: Callable[[], Coroutine[Any, Any, None]],
    fixed_now: datetime,
) -> None:
    """A public detection event fires the public-only camera's event entity."""
    public = make_public_camera(doorbell)
    public.rtsps_streams = None
    ufp_public_only.api.public_bootstrap.cameras[doorbell.id] = public
    await setup_public_only()

    entity_id = entity_registry.async_get_entity_id(
        Platform.EVENT, DOMAIN, f"{doorbell.mac}_smart_detection"
    )
    assert entity_id
    ufp_public_only.events_msg(
        ProtectEvent(
            id="smart-1",
            type=EventType.SMART_DETECT,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now,
            smart_detect_types=[SmartDetectObjectType.PERSON],
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["event_type"] == "person"
    assert state.attributes[ATTR_EVENT_ID] == "smart-1"


async def test_public_only_event_camera_added_after_setup(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    camera: Camera,
    ufp_public_only: MockUFPFixture,
    setup_public_only: Callable[[], Coroutine[Any, Any, None]],
) -> None:
    """A camera added later gets its event entities from its public add frame."""
    await setup_public_only()
    assert_entity_counts(hass, Platform.EVENT, 0, 0)

    public = make_public_camera(camera)
    public.rtsps_streams = None
    ufp_public_only.api.public_bootstrap.cameras[camera.id] = public
    msg = public_device_ws_message(public)
    msg.action = WSAction.ADD
    ufp_public_only.devices_ws_subscription(msg)
    await hass.async_block_till_done()

    assert "motion_detection" in registered_keys(
        entity_registry, Platform.EVENT, camera.mac
    )


_SENSOR_EVENT_KEYS = {"alarm", "maintenance"}
_SMOKE = {SensorFeatureCapability.SMOKE}


def _sensor_event_entity_id(
    entity_registry: EntityRegistry, sensor: Sensor, key: str
) -> str:
    entity_id = entity_registry.async_get_entity_id(
        Platform.EVENT, DOMAIN, f"{sensor.mac}_{key}"
    )
    assert entity_id
    return entity_id


def _sensor_event(
    sensor: Sensor,
    event_type: EventType,
    start: datetime,
    *,
    alarm_type: SensorAlarmType | None = None,
    end: datetime | None = None,
) -> ProtectEvent:
    return ProtectEvent(
        id="sensor-1",
        type=event_type,
        channel=ProtectEventChannel.SENSOR,
        device_id=sensor.id,
        device_mac=sensor.mac,
        start=start,
        end=end,
        alarm_type=alarm_type,
    )


async def test_sensor_event_entities(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot the event entities of a smoke detector."""
    setup_public_sensor(ufp, capabilities=_SMOKE)
    # Keep the fixture ids so the snapshot can pin the unique ids.
    await init_entry(hass, ufp, [sensor], regenerate_ids=False)

    assert registered_keys(entity_registry, Platform.EVENT, sensor.mac) == (
        _SENSOR_EVENT_KEYS
    )
    for key in sorted(_SENSOR_EVENT_KEYS):
        entity_id = _sensor_event_entity_id(entity_registry, sensor, key)
        assert entity_registry.async_get(entity_id) == snapshot(name=entity_id)
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")


@pytest.mark.parametrize(
    "capabilities",
    [
        pytest.param({SensorFeatureCapability.OPEN}, id="no_smoke"),
        pytest.param(set(), id="no_flags"),
    ],
)
async def test_sensor_event_entities_need_smoke_capability(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    capabilities: set[SensorFeatureCapability],
) -> None:
    """A sensor without the smoke capability gets no sensor event entities."""
    setup_public_sensor(ufp, capabilities=capabilities)
    await init_entry(hass, ufp, [sensor])

    assert not registered_keys(entity_registry, Platform.EVENT, sensor.mac)


@pytest.mark.parametrize(
    ("capabilities", "expected"),
    [
        pytest.param(_SMOKE, _SENSOR_EVENT_KEYS, id="smoke"),
        pytest.param({SensorFeatureCapability.OPEN}, set(), id="no_smoke"),
        pytest.param(set(), set(), id="no_flags"),
    ],
)
async def test_sensor_adopted_before_public_mirror(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    capabilities: set[SensorFeatureCapability],
    expected: set[str],
) -> None:
    """A sensor adopted before its public object is unavailable until it arrives.

    Entities the flags rule out are removed on the next setup.
    """
    public_bootstrap = make_public_bootstrap(sensors={})
    public_bootstrap.nvr = ufp.api.public_bootstrap.nvr
    ufp.api.public_bootstrap = public_bootstrap
    await init_entry(hass, ufp, [])
    sensor._api = ufp.api.bootstrap.api
    await adopt_devices(hass, ufp, [sensor], fully_adopt=True)

    assert registered_keys(entity_registry, Platform.EVENT, sensor.mac) == (
        _SENSOR_EVENT_KEYS
    )
    entity_id = _sensor_event_entity_id(entity_registry, sensor, "alarm")
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes["event_types"] == ["smoke", "co"]

    public = make_public_sensor(sensor, capabilities=capabilities)
    public_bootstrap.sensors[sensor.id] = public
    msg = public_device_ws_message(public)
    msg.action = WSAction.ADD
    ufp.devices_ws_subscription(msg)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    await hass.config_entries.async_reload(ufp.entry.entry_id)
    await hass.async_block_till_done()

    assert registered_keys(entity_registry, Platform.EVENT, sensor.mac) == expected


@pytest.mark.parametrize(
    ("capabilities", "expected"),
    [
        pytest.param(_SMOKE, _SENSOR_EVENT_KEYS, id="smoke"),
        pytest.param({SensorFeatureCapability.OPEN}, set(), id="no_smoke"),
    ],
)
async def test_sensor_adopted_after_public_mirror(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    capabilities: set[SensorFeatureCapability],
    expected: set[str],
) -> None:
    """A sensor adopted after its public object gets the entities its flags imply."""
    setup_public_sensor(ufp, capabilities=capabilities)
    await init_entry(hass, ufp, [])
    sensor._api = ufp.api.bootstrap.api
    await adopt_devices(hass, ufp, [sensor], fully_adopt=True)

    assert registered_keys(entity_registry, Platform.EVENT, sensor.mac) == expected


@pytest.mark.parametrize(
    ("event_type", "alarm_type", "key", "expected"),
    [
        pytest.param(
            EventType.SENSOR_ALARM, SensorAlarmType.SMOKE, "alarm", "smoke", id="smoke"
        ),
        pytest.param(
            EventType.SENSOR_ALARM, SensorAlarmType.CO, "alarm", "co", id="co"
        ),
        pytest.param(
            EventType.SENSOR_SMOKE_TEST,
            None,
            "maintenance",
            "self_test",
            id="self_test",
        ),
        pytest.param(
            EventType.SENSOR_SMOKE_BATTERY_LOW,
            None,
            "maintenance",
            "battery_low",
            id="battery_low",
        ),
        pytest.param(
            EventType.SENSOR_SMOKE_NEEDS_CLEANING,
            None,
            "maintenance",
            "needs_cleaning",
            id="needs_cleaning",
        ),
        pytest.param(
            EventType.SENSOR_SMOKE_FAULT,
            None,
            "maintenance",
            "smoke_fault",
            id="smoke_fault",
        ),
        pytest.param(
            EventType.SENSOR_CO_FAULT,
            None,
            "maintenance",
            "co_fault",
            id="co_fault",
        ),
        pytest.param(
            EventType.SENSOR_SMOKE_END_OF_LIFE,
            None,
            "maintenance",
            "end_of_life",
            id="end_of_life",
        ),
    ],
)
async def test_sensor_event_fires(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    fixed_now: datetime,
    event_type: EventType,
    alarm_type: SensorAlarmType | None,
    key: str,
    expected: str,
) -> None:
    """A public sensor event fires its mapped type once per event."""
    setup_public_sensor(ufp, capabilities=_SMOKE)
    await init_entry(hass, ufp, [sensor])
    entity_id = _sensor_event_entity_id(entity_registry, sensor, key)

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    event = _sensor_event(
        sensor, event_type, fixed_now - timedelta(seconds=1), alarm_type=alarm_type
    )
    ufp.events_msg(event, EventChange.STARTED)
    ufp.events_msg(event.model_copy(update={"end": fixed_now}), EventChange.ENDED)
    await hass.async_block_till_done()
    unsub()

    assert len(events) == 1
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["event_type"] == expected
    assert state.attributes[ATTR_EVENT_ID] == "sensor-1"


@pytest.mark.parametrize(
    "alarm_type",
    [
        pytest.param(SensorAlarmType.GLASS_BREAK, id="glass_break"),
        pytest.param(SensorAlarmType.UNKNOWN, id="unknown"),
        pytest.param(None, id="missing"),
    ],
)
async def test_sensor_alarm_ignores_other_types(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    fixed_now: datetime,
    alarm_type: SensorAlarmType | None,
) -> None:
    """An alarm without a smoke or CO type does not fire."""
    setup_public_sensor(ufp, capabilities=_SMOKE)
    await init_entry(hass, ufp, [sensor])
    entity_id = _sensor_event_entity_id(entity_registry, sensor, "alarm")

    ufp.events_msg(
        _sensor_event(sensor, EventType.SENSOR_ALARM, fixed_now, alarm_type=alarm_type),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["event_type"] is None


async def test_sensor_alarm_late_type(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    fixed_now: datetime,
) -> None:
    """An alarm whose type arrives on a later update fires on that update."""
    setup_public_sensor(ufp, capabilities=_SMOKE)
    await init_entry(hass, ufp, [sensor])
    entity_id = _sensor_event_entity_id(entity_registry, sensor, "alarm")

    event = _sensor_event(sensor, EventType.SENSOR_ALARM, fixed_now)
    ufp.events_msg(event, EventChange.STARTED)
    ufp.events_msg(
        event.model_copy(update={"alarm_type": SensorAlarmType.SMOKE}),
        EventChange.UPDATED,
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["event_type"] == "smoke"


@pytest.mark.parametrize(
    "started_update",
    [
        pytest.param({}, id="born_closed"),
        pytest.param({"alarm_type": None, "end": None}, id="type_on_end"),
    ],
)
async def test_sensor_alarm_first_seen_ended(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    fixed_now: datetime,
    started_update: dict[str, Any],
) -> None:
    """An alarm still fires once when its type or start arrives with the end."""
    setup_public_sensor(ufp, capabilities=_SMOKE)
    await init_entry(hass, ufp, [sensor])
    entity_id = _sensor_event_entity_id(entity_registry, sensor, "alarm")

    events: list[HAEvent] = []

    @callback
    def _capture(event: HAEvent) -> None:
        events.append(event)

    unsub = async_track_state_change_event(hass, entity_id, _capture)
    # uiprotect dispatches an event that opens and closes at once as STARTED
    # and ENDED, both carrying the end.
    ended = _sensor_event(
        sensor,
        EventType.SENSOR_ALARM,
        fixed_now - timedelta(seconds=5),
        alarm_type=SensorAlarmType.SMOKE,
        end=fixed_now,
    )
    ufp.events_msg(ended.model_copy(update=started_update), EventChange.STARTED)
    ufp.events_msg(ended, EventChange.ENDED)
    await hass.async_block_till_done()
    unsub()

    assert len(events) == 1
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["event_type"] == "smoke"


@pytest.mark.parametrize(
    "capabilities",
    [
        pytest.param({SensorFeatureCapability.OPEN}, id="no_smoke"),
        pytest.param(set(), id="no_flags"),
    ],
)
async def test_unsupported_sensor_event_entities_removed(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
    capabilities: set[SensorFeatureCapability],
) -> None:
    """Setup removes event entities of sensors without the smoke capability."""
    for key in _SENSOR_EVENT_KEYS:
        entity_registry.async_get_or_create(
            Platform.EVENT, DOMAIN, f"{sensor.mac}_{key}", config_entry=ufp.entry
        )
    setup_public_sensor(ufp, capabilities=capabilities)
    await init_entry(hass, ufp, [sensor], regenerate_ids=False)

    assert not registered_keys(entity_registry, Platform.EVENT, sensor.mac)


async def test_sensor_without_public_mirror_at_setup(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    sensor: Sensor,
) -> None:
    """A sensor not yet mirrored publicly at setup waits for its feature flags."""
    public_bootstrap = make_public_bootstrap(sensors={})
    public_bootstrap.nvr = ufp.api.public_bootstrap.nvr
    ufp.api.public_bootstrap = public_bootstrap
    await init_entry(hass, ufp, [sensor])

    assert registered_keys(entity_registry, Platform.EVENT, sensor.mac) == (
        _SENSOR_EVENT_KEYS
    )
    state = hass.states.get(_sensor_event_entity_id(entity_registry, sensor, "alarm"))
    assert state
    assert state.state == STATE_UNAVAILABLE


async def test_adopted_light_gets_no_sensor_events(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
) -> None:
    """Only adopted sensors get the sensor event entities."""
    await init_entry(hass, ufp, [])
    light._api = ufp.api.bootstrap.api
    await adopt_devices(hass, ufp, [light], fully_adopt=True)

    assert not registered_keys(entity_registry, Platform.EVENT, light.mac)


@pytest.mark.parametrize(
    ("capabilities", "expected"),
    [
        pytest.param(_SMOKE, _SENSOR_EVENT_KEYS, id="smoke"),
        pytest.param({SensorFeatureCapability.OPEN}, set(), id="no_smoke"),
    ],
)
@pytest.mark.usefixtures("hass")
async def test_public_only_sensor_event_entities(
    entity_registry: EntityRegistry,
    sensor: Sensor,
    ufp_public_only: MockUFPFixture,
    setup_public_only: Callable[[], Coroutine[Any, Any, None]],
    capabilities: set[SensorFeatureCapability],
    expected: set[str],
) -> None:
    """A public-only entry builds the sensor event entities at setup."""
    public = make_public_sensor(sensor, capabilities=capabilities)
    ufp_public_only.api.public_bootstrap.sensors[sensor.id] = public
    await setup_public_only()

    assert registered_keys(entity_registry, Platform.EVENT, sensor.mac) == expected


async def test_public_only_sensor_added_after_setup(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    sensor: Sensor,
    ufp_public_only: MockUFPFixture,
    setup_public_only: Callable[[], Coroutine[Any, Any, None]],
) -> None:
    """A sensor added later gets its event entities from its public add frame."""
    await setup_public_only()
    assert_entity_counts(hass, Platform.EVENT, 0, 0)

    public = make_public_sensor(sensor, capabilities=_SMOKE)
    ufp_public_only.api.public_bootstrap.sensors[sensor.id] = public
    msg = public_device_ws_message(public)
    msg.action = WSAction.ADD
    ufp_public_only.devices_ws_subscription(msg)
    await hass.async_block_till_done()

    assert registered_keys(entity_registry, Platform.EVENT, sensor.mac) == (
        _SENSOR_EVENT_KEYS
    )


async def test_event_keeps_timestamp_when_hass_stops(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    doorbell: Camera,
    unadopted_camera: Camera,
    fixed_now: datetime,
) -> None:
    """Stopping Home Assistant leaves the event timestamp for the restore dump."""
    setup_public_camera(ufp)
    subscribe_messages = ufp.api.subscribe_devices_websocket
    subscribe_state = ufp.api.subscribe_devices_websocket_state
    state_callbacks: list[Callable[[WebsocketState], None]] = []

    def subscribe_devices_websocket_state(
        state_callback: Callable[[WebsocketState], None],
    ) -> Callable[[], None]:
        subscribe_state(state_callback)
        state_callbacks.append(state_callback)
        return lambda: state_callbacks.remove(state_callback)

    def subscribe_devices_websocket(
        ws_callback: Callable[[WSSubscriptionMessage], None],
    ) -> Callable[[], None]:
        subscribe_messages(ws_callback)

        # The library stops the websocket with its last message subscriber
        # and reports the disconnect to the remaining state subscribers.
        def unsubscribe() -> None:
            for state_callback in state_callbacks:
                state_callback(WebsocketState.DISCONNECTED)

        return unsubscribe

    ufp.api.subscribe_devices_websocket = subscribe_devices_websocket
    ufp.api.subscribe_devices_websocket_state = subscribe_devices_websocket_state
    await init_entry(hass, ufp, [doorbell, unadopted_camera])
    _, entity_id = await ids_from_device_description(
        hass, Platform.EVENT, doorbell, EVENT_DESCRIPTIONS[0]
    )
    ufp.events_msg(
        ProtectEvent(
            id="test_ring_event",
            type=EventType.RING,
            channel=ProtectEventChannel.DETECTION,
            device_id=doorbell.id,
            device_mac=doorbell.mac,
            start=fixed_now - timedelta(seconds=1),
            end=fixed_now,
        ),
        EventChange.STARTED,
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id) == state
