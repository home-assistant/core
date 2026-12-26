"""The tests for the Ring switch platform."""

import logging
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import make_mocked_request
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from pytest_homeassistant.typing import WebSocketGenerator
import ring_doorbell
from ring_doorbell.webrtcstream import RingWebRtcMessage
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.camera import (
    DOMAIN as CAMERA_DOMAIN,
    CameraEntityFeature,
    StreamType,
    async_get_image,
    async_get_mjpeg_stream,
    get_camera_from_entity_id,
)
from homeassistant.components.labs import async_update_preview_feature
from homeassistant.components.ring.camera import FORCE_REFRESH_INTERVAL
from homeassistant.components.ring.const import SCAN_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.aiohttp import MockStreamReader

from .common import MockConfigEntry, setup_platform
from .device_mocks import FRONT_DEVICE_ID, FRONT_DOOR_DEVICE_ID, INGRESS_DEVICE_ID

SMALLEST_VALID_JPEG = (
    "ffd8ffe000104a46494600010101004800480000ffdb00430003020202020203020202030303030406040404040408060"
    "6050609080a0a090809090a0c0f0c0a0b0e0b09090d110d0e0f101011100a0c12131210130f101010ffc9000b08000100"
    "0101011100ffcc000600101005ffda0008010100003f00d2cf20ffd9"
)
SMALLEST_VALID_JPEG_BYTES = bytes.fromhex(SMALLEST_VALID_JPEG)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_states(
    hass: HomeAssistant,
    mock_ring_client: Mock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test states."""
    mock_config_entry.add_to_hass(hass)
    # Patch getrandbits so the access_token doesn't change on camera attributes
    with patch("random.SystemRandom.getrandbits", return_value=123123123123):
        await setup_platform(hass, Platform.CAMERA)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("entity_name", "expected_state", "friendly_name"),
    [
        ("camera.internal_last_recording", True, "Internal Last recording"),
        ("camera.front_last_recording", None, "Front Last recording"),
    ],
    ids=["On", "Off"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_motion_detection_state_reports_correctly(
    hass: HomeAssistant,
    mock_ring_client,
    entity_name,
    expected_state,
    friendly_name,
) -> None:
    """Tests that the initial state of a device that should be off is correct."""
    await setup_platform(hass, Platform.CAMERA)

    state = hass.states.get(entity_name)
    assert state.attributes.get("motion_detection") is expected_state
    assert state.attributes.get("friendly_name") == friendly_name


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_motion_detection_can_be_turned_on_and_off(
    hass: HomeAssistant,
    mock_ring_client,
) -> None:
    """Tests the siren turns on correctly."""
    await setup_platform(hass, Platform.CAMERA)

    state = hass.states.get("camera.front_last_recording")
    assert state.attributes.get("motion_detection") is not True

    await hass.services.async_call(
        "camera",
        "enable_motion_detection",
        {"entity_id": "camera.front_last_recording"},
        blocking=True,
    )

    await hass.async_block_till_done()

    state = hass.states.get("camera.front_last_recording")
    assert state.attributes.get("motion_detection") is True

    await hass.services.async_call(
        "camera",
        "disable_motion_detection",
        {"entity_id": "camera.front_last_recording"},
        blocking=True,
    )

    await hass.async_block_till_done()

    state = hass.states.get("camera.front_last_recording")
    assert state.attributes.get("motion_detection") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_motion_detection_not_supported(
    hass: HomeAssistant,
    mock_ring_client,
    mock_ring_devices,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tests the siren turns on correctly."""
    front_camera_mock = mock_ring_devices.get_device(765432)
    has_capability = front_camera_mock.has_capability.side_effect

    def _has_capability(capability):
        if capability == "motion_detection":
            return False
        return has_capability(capability)

    front_camera_mock.has_capability.side_effect = _has_capability

    await setup_platform(hass, Platform.CAMERA)

    state = hass.states.get("camera.front_last_recording")
    assert state.attributes.get("motion_detection") is None

    await hass.services.async_call(
        "camera",
        "enable_motion_detection",
        {"entity_id": "camera.front_last_recording"},
        blocking=True,
    )

    await hass.async_block_till_done()
    state = hass.states.get("camera.front_last_recording")
    assert state.attributes.get("motion_detection") is None
    assert (
        "Entity camera.front_last_recording does not have motion detection capability"
        in caplog.text
    )


@pytest.mark.parametrize(
    ("exception_type", "reauth_expected"),
    [
        (ring_doorbell.AuthenticationError, True),
        (ring_doorbell.RingTimeout, False),
        (ring_doorbell.RingError, False),
    ],
    ids=["Authentication", "Timeout", "Other"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_motion_detection_errors_when_turned_on(
    hass: HomeAssistant,
    mock_ring_client,
    mock_ring_devices,
    exception_type,
    reauth_expected,
) -> None:
    """Tests the motion detection errors are handled correctly."""
    await setup_platform(hass, Platform.CAMERA)
    config_entry = hass.config_entries.async_entries("ring")[0]

    assert not any(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))

    front_camera_mock = mock_ring_devices.get_device(765432)
    front_camera_mock.async_set_motion_detection.side_effect = exception_type

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "camera",
            "enable_motion_detection",
            {"entity_id": "camera.front_last_recording"},
            blocking=True,
        )
    await hass.async_block_till_done()
    front_camera_mock.async_set_motion_detection.assert_called_once()
    assert (
        any(
            flow
            for flow in config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})
            if flow["handler"] == "ring"
        )
        == reauth_expected
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_handle_mjpeg_stream(
    hass: HomeAssistant,
    mock_ring_client,
    mock_ring_devices,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test camera returns handle mjpeg stream when available."""
    await setup_platform(hass, Platform.CAMERA)

    front_camera_mock = mock_ring_devices.get_device(765432)
    front_camera_mock.async_recording_url.return_value = None

    state = hass.states.get("camera.front_last_recording")
    assert state is not None

    mock_request = make_mocked_request("GET", "/", headers={"token": "x"})

    # history not updated yet
    front_camera_mock.async_history.assert_not_called()
    front_camera_mock.async_recording_url.assert_not_called()
    stream = await async_get_mjpeg_stream(
        hass, mock_request, "camera.front_last_recording"
    )
    assert stream is None

    # Video url will be none so no  stream
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    front_camera_mock.async_history.assert_called_once()
    front_camera_mock.async_recording_url.assert_called()

    stream = await async_get_mjpeg_stream(
        hass, mock_request, "camera.front_last_recording"
    )
    assert stream is None

    # Stop the history updating so we can update the values manually
    front_camera_mock.async_history = AsyncMock()
    front_camera_mock.last_history = front_camera_mock.last_history[:1]
    front_camera_mock.last_history[0]["recording"] = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    front_camera_mock.async_recording_url.assert_called()
    stream = await async_get_mjpeg_stream(
        hass, mock_request, "camera.front_last_recording"
    )
    assert stream is None

    # If the history id hasn't changed the camera will not check again for the video url
    # until the FORCE_REFRESH_INTERVAL has passed
    front_camera_mock.last_history[0]["recording"] = {"status": "ready"}
    front_camera_mock.async_recording_url = AsyncMock(return_value="http://dummy.url")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    front_camera_mock.async_recording_url.assert_not_called()

    stream = await async_get_mjpeg_stream(
        hass, mock_request, "camera.front_last_recording"
    )
    assert stream is None

    freezer.tick(FORCE_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    front_camera_mock.async_recording_url.assert_called()

    # Now the stream should be returned
    stream_reader = MockStreamReader(SMALLEST_VALID_JPEG_BYTES)
    with patch("homeassistant.components.ring.camera.CameraMjpeg") as mock_camera:
        mock_camera.return_value.get_reader = AsyncMock(return_value=stream_reader)
        mock_camera.return_value.open_camera = AsyncMock()
        mock_camera.return_value.close = AsyncMock()

        stream = await async_get_mjpeg_stream(
            hass, mock_request, "camera.front_last_recording"
        )
        assert stream is not None
        # Check the stream has been read
        assert not await stream_reader.read(-1)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ring_client")
async def test_camera_skips_newer_event_without_ready_recording(
    hass: HomeAssistant,
    mock_ring_devices: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Use a ready clip behind a newer history marker."""
    await setup_platform(hass, Platform.CAMERA)

    front_camera = mock_ring_devices.get_device(FRONT_DEVICE_ID)
    front_camera.async_history.side_effect = None
    front_camera.last_history = [
        {"id": 4, "kind": "live_view_started", "recording": None},
        {"id": 3, "kind": "live_view_started", "recording": {"status": "not ready"}},
        {"id": 2, "kind": "motion", "recording": {"status": "ready"}},
        {"id": 1, "kind": "ding", "recording": {"status": "ready"}},
    ]

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("camera.front_last_recording")
    assert state is not None
    assert state.attributes["last_video_id"] == 2
    assert state.attributes["video_url"] == "http://dummy.url"
    front_camera.async_recording_url.assert_awaited_with(2)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ring_client")
async def test_last_recording_image(
    hass: HomeAssistant,
    mock_ring_devices: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Get a still from the last recording when it becomes available."""
    await setup_platform(hass, Platform.CAMERA)
    device = mock_ring_devices.get_device(FRONT_DEVICE_ID)

    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, "camera.front_last_recording")

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    with patch(
        "homeassistant.components.ring.camera.ffmpeg.async_get_image",
        return_value=SMALLEST_VALID_JPEG_BYTES,
    ) as get_frame:
        image = await async_get_image(hass, "camera.front_last_recording")
    assert image.content == SMALLEST_VALID_JPEG_BYTES
    get_frame.assert_awaited_once()
    device.async_take_snapshot.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ring_client")
@pytest.mark.parametrize(
    ("device_id", "camera_name"),
    [
        pytest.param(FRONT_DOOR_DEVICE_ID, "front_door", id="doorbell"),
        pytest.param(FRONT_DEVICE_ID, "front", id="stickup-camera"),
    ],
)
async def test_existing_cameras_without_capability_flags(
    hass: HomeAssistant, mock_ring_devices: Mock, device_id: int, camera_name: str
) -> None:
    """Keep live view and subscribed recordings for unrecognized camera kinds."""
    device = mock_ring_devices.get_device(device_id)
    device.has_subscription = True
    device.has_capability.side_effect = None
    device.has_capability.return_value = False
    await setup_platform(hass, Platform.CAMERA)

    state = hass.states.get(f"camera.{camera_name}_live_view")
    assert state is not None
    assert state.attributes["supported_features"] & CameraEntityFeature.STREAM
    assert hass.states.get(f"camera.{camera_name}_last_recording") is not None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ring_client")
async def test_audio_intercom_has_no_camera(hass: HomeAssistant) -> None:
    """An audio-only intercom must not expose either camera entity."""
    await setup_platform(hass, Platform.CAMERA)

    assert hass.states.get("camera.ingress_live_view") is None
    assert hass.states.get("camera.ingress_last_recording") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ring_client")
@pytest.mark.parametrize("has_subscription", [True, False])
async def test_video_intercom_live_view(
    hass: HomeAssistant,
    mock_ring_devices: Mock,
    has_subscription: bool,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A video intercom supplies snapshots and a live stream."""
    device = mock_ring_devices.other[0]
    device.kind = "intercom_handset_video"
    device.has_subscription = has_subscription
    device.async_take_snapshot.return_value = SMALLEST_VALID_JPEG_BYTES
    mock_ring_devices.live_view_devices.append(device)
    await setup_platform(hass, Platform.CAMERA)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("camera.ingress_last_recording") is None
    entity_id = "camera.ingress_live_view"
    image = await async_get_image(hass, entity_id)
    assert image.content == SMALLEST_VALID_JPEG_BYTES
    device.async_take_snapshot.assert_awaited()
    camera = get_camera_from_entity_id(hass, entity_id)
    await camera.async_handle_async_webrtc_offer("offer", "session", Mock())
    device.generate_async_webrtc_stream.assert_awaited_once()


@pytest.mark.usefixtures("mock_ring_client")
@pytest.mark.parametrize("has_subscription", [True, False])
async def test_live_view_snapshot(
    hass: HomeAssistant, mock_ring_devices: Mock, has_subscription: bool
) -> None:
    """Get a live view snapshot before any recording exists."""
    device = mock_ring_devices.get_device(FRONT_DEVICE_ID)
    device.has_subscription = has_subscription
    device.async_take_snapshot.return_value = SMALLEST_VALID_JPEG_BYTES
    await setup_platform(hass, Platform.CAMERA)

    image = await async_get_image(hass, "camera.front_live_view")

    assert image.content == SMALLEST_VALID_JPEG_BYTES
    device.async_take_snapshot.assert_awaited_once_with(max_wait=3)
    device.async_recording_url.assert_not_awaited()


@pytest.mark.usefixtures("mock_ring_client")
async def test_snapshot_unavailable_without_recording(
    hass: HomeAssistant,
    mock_ring_devices: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Report a snapshot error when the account has no recording to fall back to."""
    device = mock_ring_devices.get_device(FRONT_DEVICE_ID)
    device.has_subscription = False
    device.async_take_snapshot.side_effect = ring_doorbell.RingTimeout()
    await setup_platform(hass, Platform.CAMERA)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    with pytest.raises(HomeAssistantError) as exc:
        await async_get_image(hass, "camera.front_live_view")
    assert exc.value.translation_key == "api_timeout"
    device.async_recording_url.assert_not_awaited()


@pytest.mark.usefixtures("mock_ring_client")
async def test_snapshot_authentication_failure(
    hass: HomeAssistant,
    mock_ring_devices: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Start reauthentication even when a recording is available."""
    await setup_platform(hass, Platform.CAMERA)
    entry = hass.config_entries.async_entries("ring")[0]
    device = mock_ring_devices.get_device(FRONT_DEVICE_ID)
    device.async_take_snapshot.side_effect = ring_doorbell.AuthenticationError()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("camera.front_live_view").attributes["video_url"]
    assert not any(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    with (
        patch(
            "homeassistant.components.ring.camera.ffmpeg.async_get_image"
        ) as get_frame,
        pytest.raises(HomeAssistantError) as exc,
    ):
        await async_get_image(hass, "camera.front_live_view")
    assert exc.value.translation_key == "api_authentication"
    get_frame.assert_not_called()
    await hass.async_block_till_done()
    assert any(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.usefixtures("mock_ring_client")
@pytest.mark.parametrize(
    "snapshot_result",
    [
        pytest.param(b"", id="empty"),
        pytest.param(ring_doorbell.RingTimeout(), id="timeout"),
        pytest.param(TimeoutError(), id="body_read_timeout"),
        pytest.param(ring_doorbell.RingError(), id="truncated_snapshot"),
    ],
)
async def test_live_view_snapshot_falls_back_to_recording(
    hass: HomeAssistant,
    mock_ring_devices: Mock,
    freezer: FrozenDateTimeFactory,
    snapshot_result: bytes | ring_doorbell.RingError | TimeoutError,
) -> None:
    """Use a recording frame when the camera cannot supply a snapshot."""
    await setup_platform(hass, Platform.CAMERA)
    device = mock_ring_devices.get_device(FRONT_DEVICE_ID)
    device.async_take_snapshot.side_effect = [snapshot_result]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    with patch(
        "homeassistant.components.ring.camera.ffmpeg.async_get_image",
        return_value=SMALLEST_VALID_JPEG_BYTES,
    ) as get_frame:
        image = await async_get_image(hass, "camera.front_live_view")
    assert image.content == SMALLEST_VALID_JPEG_BYTES
    get_frame.assert_awaited_once()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_stream_attributes(
    hass: HomeAssistant,
    mock_ring_client: Mock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test stream attributes."""
    await setup_platform(hass, Platform.CAMERA)

    # Live view
    state = hass.states.get("camera.front_live_view")
    supported_features = state.attributes.get("supported_features")
    assert supported_features is CameraEntityFeature.STREAM
    camera = get_camera_from_entity_id(hass, "camera.front_live_view")
    assert camera.camera_capabilities.frontend_stream_types == {StreamType.WEB_RTC}

    # Last recording
    state = hass.states.get("camera.front_last_recording")
    supported_features = state.attributes.get("supported_features")
    assert supported_features is CameraEntityFeature(0)
    camera = get_camera_from_entity_id(hass, "camera.front_last_recording")
    assert camera.camera_capabilities.frontend_stream_types == set()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("entity_id", "labs_enabled", "expected_two_way_audio"),
    [
        pytest.param("camera.front_live_view", True, True, id="live_view"),
        pytest.param("camera.front_live_view", False, False, id="labs_disabled"),
        pytest.param("camera.front_last_recording", True, False, id="last_recording"),
    ],
)
async def test_camera_two_way_audio(
    hass: HomeAssistant,
    mock_ring_client: Mock,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    labs_enabled: bool,
    expected_two_way_audio: bool,
) -> None:
    """Test two way audio capability of the camera entities."""
    assert await async_setup_component(hass, "labs", {})
    assert await async_setup_component(hass, CAMERA_DOMAIN, {})
    await async_update_preview_feature(
        hass, CAMERA_DOMAIN, "two_way_audio", labs_enabled
    )
    await setup_platform(hass, Platform.CAMERA)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "camera/capabilities", "entity_id": entity_id}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"]["two_way_audio"] is expected_two_way_audio


@pytest.mark.usefixtures("mock_ring_client")
@pytest.mark.parametrize(
    ("device_id", "entity_id"),
    [
        pytest.param(FRONT_DEVICE_ID, "camera.front_live_view", id="stickup-camera"),
        pytest.param(
            INGRESS_DEVICE_ID, "camera.ingress_live_view", id="video-intercom"
        ),
    ],
)
async def test_camera_webrtc(
    hass: HomeAssistant,
    mock_ring_devices: Mock,
    device_id: int,
    entity_id: str,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test WebRTC interactions."""
    camera_mock = mock_ring_devices.get_device(device_id)
    if device_id == INGRESS_DEVICE_ID:
        camera_mock.kind = "intercom_handset_video"
        mock_ring_devices.live_view_devices.append(camera_mock)
    caplog.set_level(logging.ERROR)
    await setup_platform(hass, Platform.CAMERA)
    client = await hass_ws_client(hass)

    # sdp offer
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/offer",
            "entity_id": entity_id,
            "offer": "v=0\r\n",
        }
    )
    response = await client.receive_json()
    assert response
    assert response.get("success") is True
    subscription_id = response["id"]
    assert not caplog.text

    camera_mock.generate_async_webrtc_stream.assert_called_once()
    args = camera_mock.generate_async_webrtc_stream.call_args.args
    session_id = args[1]
    on_message = args[2]

    # receive session
    response = await client.receive_json()
    event = response.get("event")
    assert event
    assert event.get("type") == "session"
    assert not caplog.text

    # Ring candidate
    on_message(RingWebRtcMessage(candidate="candidate", sdp_m_line_index=1))
    response = await client.receive_json()
    event = response.get("event")
    assert event
    assert event.get("type") == "candidate"
    assert not caplog.text

    # Error message
    on_message(RingWebRtcMessage(error_code=1, error_message="error"))
    response = await client.receive_json()
    event = response.get("event")
    assert event
    assert event.get("type") == "error"
    assert not caplog.text

    # frontend candidate
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/candidate",
            "entity_id": entity_id,
            "session_id": session_id,
            "candidate": {"candidate": "candidate", "sdpMLineIndex": 1},
        }
    )
    response = await client.receive_json()
    assert response
    assert response.get("success") is True
    assert not caplog.text
    camera_mock.on_webrtc_candidate.assert_called_once()

    # Invalid frontend candidate
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/candidate",
            "entity_id": entity_id,
            "session_id": session_id,
            "candidate": {"candidate": "candidate", "sdpMid": "1"},
        }
    )
    response = await client.receive_json()
    assert response
    assert response.get("success") is False
    assert response["error"]["code"] == "home_assistant_error"
    error_msg = f"Error negotiating stream for {camera_mock.name}"
    assert error_msg in response["error"].get("message")
    assert error_msg in caplog.text
    camera_mock.on_webrtc_candidate.assert_called_once()

    # Answer message
    caplog.clear()
    on_message(RingWebRtcMessage(answer="v=0\r\n"))
    response = await client.receive_json()
    event = response.get("event")
    assert event
    assert event.get("type") == "answer"
    assert not caplog.text

    # Unsubscribe/Close session
    camera_mock.sync_close_webrtc_stream.assert_not_called()
    await client.send_json_auto_id(
        {
            "type": "unsubscribe_events",
            "subscription": subscription_id,
        }
    )

    response = await client.receive_json()
    assert response
    assert response.get("success") is True
    camera_mock.sync_close_webrtc_stream.assert_called_once()
