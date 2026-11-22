"""Test Hikvision cameras."""

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyhik.isapi import ISAPIAuthError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.camera import (
    DATA_COMPONENT as CAMERA_DATA_COMPONENT,
    Camera,
    CameraWebRTCProvider,
    DynamicStreamSettings,
    WebRTCSendMessage,
    async_get_image,
    async_get_stream_source,
    async_register_webrtc_provider,
)
from homeassistant.components.hikvision import STREAM_CREDENTIALS
from homeassistant.components.hikvision.const import DOMAIN
from homeassistant.components.hikvision.coordinator import (
    SCAN_INTERVAL,
    async_mark_login_rejected,
)
from homeassistant.components.stream import Stream
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import TEST_DEVICE_ID, TEST_DEVICE_NAME, TEST_HOST


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to load during test."""
    return [Platform.CAMERA]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all camera entities."""
    with patch("random.SystemRandom.getrandbits", return_value=123123123123):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_nvr_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test NVR camera entities with multiple channels."""
    mock_hikcamera.return_value.get_type = "NVR"

    with patch("random.SystemRandom.getrandbits", return_value=123123123123):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_nvr_entities_with_channel_names(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test NVR camera entities use custom channel names when available."""
    mock_hikcamera.return_value.get_type = "NVR"

    with patch("random.SystemRandom.getrandbits", return_value=123123123123):
        await setup_integration(hass, mock_config_entry)

    # Verify device names use channel names instead of "Channel N"
    device_1 = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_1"), mock_config_entry.entry_id
    )
    assert device_1 is not None
    assert device_1.name == "Front Camera channel 1"

    device_2 = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_2"), mock_config_entry.entry_id
    )
    assert device_2 is not None
    assert device_2.name == "Front Camera channel 2"


async def test_camera_device_info(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test camera is linked to device."""
    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry.name == TEST_DEVICE_NAME
    assert device_entry.manufacturer == "Hikvision"
    assert device_entry.model == "Camera"


async def test_camera_no_channels_creates_single_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test camera created when device returns no channels."""
    mock_hikcamera.return_value.get_channels.return_value = []

    await setup_integration(hass, mock_config_entry)

    # Single camera should be created for channel 1
    states = hass.states.async_entity_ids("camera")
    assert len(states) == 1

    state = hass.states.get("camera.front_camera")
    assert state is not None


async def test_camera_image(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test getting camera image."""
    await setup_integration(hass, mock_config_entry)

    image = await async_get_image(hass, "camera.front_camera")
    assert image.content == b"fake_image_data"

    # Verify get_snapshot was called with channel 1
    mock_hikcamera.return_value.get_snapshot.assert_called_with(1)


async def test_camera_image_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test camera image error handling."""
    mock_hikcamera.return_value.get_snapshot.side_effect = Exception("Connection error")

    await setup_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError, match="Error getting image"):
        await async_get_image(hass, "camera.front_camera")


async def test_camera_stream_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test camera stream source URL."""
    await setup_integration(hass, mock_config_entry)

    stream_url = await async_get_stream_source(hass, "camera.front_camera")

    # Verify RTSP URL from library
    assert stream_url is not None
    assert stream_url.startswith("rtsp://")
    assert f"@{TEST_HOST}:554/Streaming/Channels/1" in stream_url

    # Verify get_stream_url was called with channel 1
    mock_hikcamera.return_value.get_stream_url.assert_called_with(1, stream_type=1)


async def test_substream_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the substream camera is created but disabled by default."""
    await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get_entity_id(
        "camera", DOMAIN, f"{TEST_DEVICE_ID}_1_substream"
    )
    assert entry is not None
    assert (
        entity_registry.async_get(entry).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    assert hass.states.get(entry) is None
    # The main stream keeps its original unique ID and stays enabled
    assert hass.states.get("camera.front_camera") is not None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_substream_stream_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the substream camera requests the substream URL."""
    camera = mock_hikcamera.return_value
    camera.get_stream_url.side_effect = lambda channel, stream_type=1: (
        f"rtsp://u:p@{TEST_HOST}:554/Streaming/Channels/{stream_type}"
    )
    await setup_integration(hass, mock_config_entry)

    stream_url = await async_get_stream_source(hass, "camera.front_camera_substream")

    assert stream_url is not None
    assert stream_url.endswith("/Streaming/Channels/2")
    camera.get_stream_url.assert_called_with(1, stream_type=2)


async def test_camera_unavailable_when_stream_disconnected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the camera goes unavailable when the event stream disconnects."""
    camera = mock_hikcamera.return_value
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("camera.front_camera")
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    # pyhik notifies every registered callback when the stream drops
    camera.stream_connected = False
    callback_func = camera.add_update_callback.call_args_list[0][0][0]
    callback_func("stream disconnected")
    await hass.async_block_till_done()

    state = hass.states.get("camera.front_camera")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_camera_callback_removed_with_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the pyhik callback is unregistered when the entity is removed."""
    camera = mock_hikcamera.return_value
    await setup_integration(hass, mock_config_entry)

    added = [
        c.args
        for c in camera.add_update_callback.call_args_list
        if c.args[1] == f"{TEST_DEVICE_ID}.camera.1"
    ]
    assert len(added) == 1
    camera.remove_update_callback.assert_not_called()

    entity_registry.async_remove("camera.front_camera")
    await hass.async_block_till_done()

    camera.remove_update_callback.assert_called_once_with(*added[0])


# The image settings are polled while the switches use them.
@pytest.mark.parametrize("platforms", [[Platform.CAMERA, Platform.SWITCH]])
async def test_rejected_password_stops_snapshots_and_video(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test nothing more logs in with a password the device rejected.

    Snapshots and stream URLs are refused, and the video is stopped: a running
    stream, also a preloaded one, and the WebRTC provider. Repeated failed logins
    can lock the account.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.front_camera")
    assert entity is not None
    preferences = DynamicStreamSettings(preload_stream=True)
    stream = Stream(hass, "rtsp://example.invalid", {}, MagicMock(), preferences)
    entity.stream = stream
    camera = mock_hikcamera.return_value
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    with (
        patch.object(Stream, "_stop") as stop_worker,
        patch.object(entity, "async_refresh_providers") as refresh_providers,
    ):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # Stream.stop() itself leaves the worker of a preloaded stream running.
    stop_worker.assert_awaited_once()
    assert entity.stream is None
    # The user's choice is kept for the next camera entity.
    assert preferences.preload_stream
    refresh_providers.assert_awaited_once()
    snapshots = camera.get_snapshot.call_count
    with pytest.raises(HomeAssistantError, match="rejected the username or password"):
        await entity.async_camera_image()
    assert await async_get_stream_source(hass, "camera.front_camera") is None
    assert camera.get_snapshot.call_count == snapshots
    camera.get_stream_url.assert_not_called()


class _SlowProvider(CameraWebRTCProvider):
    """A WebRTC provider whose registration of a camera waits to be released."""

    def __init__(self) -> None:
        """Initialize the provider."""
        self.registering = asyncio.Event()
        self.release = asyncio.Event()
        self.unregistered: list[Camera] = []

    @property
    def domain(self) -> str:
        """Return the domain of the provider."""
        return "slow_test"

    def async_is_supported(self, stream_source: str) -> bool:
        """Support every stream."""
        return True

    async def async_handle_async_webrtc_offer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Answer nothing."""

    async def async_on_webrtc_candidate(self, session_id: str, candidate: Any) -> None:
        """Take no candidate."""

    async def async_register_camera(self, camera: Camera) -> None:
        """Wait, as go2rtc can while it starts preloading the stream."""
        self.registering.set()
        await self.release.wait()

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Record the camera."""
        self.unregistered.append(camera)


class _SlowToUnregisterProvider(_SlowProvider):
    """A provider whose first unregistration waits, as go2rtc closing a session.

    It records what it is asked, in order.
    """

    def __init__(self) -> None:
        """Initialize the provider."""
        super().__init__()
        self.unregistering = asyncio.Event()
        self.calls: list[tuple[str, Camera]] = []

    async def async_register_camera(self, camera: Camera) -> None:
        """Register at once."""
        self.calls.append(("register", camera))

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Wait the first time only."""
        first = not self.unregistering.is_set()
        self.unregistering.set()
        if first:
            await self.release.wait()
        self.calls.append(("unregistered", camera))


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reload_waits_for_the_old_camera_to_be_unregistered(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the old camera is unregistered before the reload registers the new one.

    The rejection's unregistration is under way, slow: the removal of the old
    camera would otherwise unregister it again at once, the new one would be
    registered, and the old unregistration, ending, would stop its preloading.
    """
    await setup_integration(hass, mock_config_entry)
    provider = _SlowToUnregisterProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    old = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.front_camera")
    assert provider.calls == [("register", old)]

    async_mark_login_rejected(hass, mock_config_entry)
    await provider.unregistering.wait()
    reload = hass.async_create_task(
        hass.config_entries.async_reload(mock_config_entry.entry_id)
    )
    await asyncio.sleep(0.1)
    # The reload waits for the old unregistration.
    assert not reload.done()
    provider.release.set()
    assert await reload
    await hass.async_block_till_done()

    new = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.front_camera")
    assert new is not old
    assert provider.calls == [
        ("register", old),
        ("unregistered", old),
        ("register", new),
    ]
    assert new.webrtc_provider is provider
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_while_a_provider_registers_unregisters_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the refresh of a rejection waits for a registration under way.

    It would otherwise find no provider yet, and leave the one registered with the
    rejected credentials, preloading the stream with them.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.front_camera")
    assert entity is not None
    provider = _SlowProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await provider.registering.wait()

    async_mark_login_rejected(hass, mock_config_entry)
    await asyncio.sleep(0)
    provider.release.set()
    await hass.async_block_till_done()

    assert entity.webrtc_provider is None
    assert provider.unregistered == [entity]
    unregister()


async def test_a_rejection_while_the_camera_is_added_unregisters_its_provider(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a rejection during the first registration with a provider is not missed.

    Core registers the camera with its WebRTC provider before the camera listens
    for rejections: the signal comes before the listener exists.
    """
    assert await async_setup_component(hass, "camera", {})
    provider = _SlowProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await provider.registering.wait()

    async_mark_login_rejected(hass, mock_config_entry)
    provider.release.set()
    await setup
    await hass.async_block_till_done()

    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.front_camera")
    assert entity is not None
    assert entity.webrtc_provider is None
    assert provider.unregistered == [entity]
    unregister()


async def test_a_snapshot_waiting_for_a_worker_is_not_sent_once_rejected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a snapshot queued before the credentials were rejected is not sent.

    The executor can be busy: the job checks again when it runs.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.front_camera")
    assert entity is not None
    add_executor_job = hass.async_add_executor_job

    def _rejected_while_queued(target: Any, *args: Any) -> Any:
        async_mark_login_rejected(hass, mock_config_entry)
        return add_executor_job(target, *args)

    with (
        patch.object(
            hass, "async_add_executor_job", side_effect=_rejected_while_queued
        ),
        pytest.raises(HomeAssistantError, match="rejected the username or password"),
    ):
        await entity.async_camera_image()

    mock_hikcamera.return_value.get_snapshot.assert_not_called()


async def test_password_refused_to_the_event_stream_stops_the_video(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a camera without image settings stops its video once the stream is refused.

    The event stream is what notices a changed password on such a camera. A
    snapshot is refused from the moment pyHik records it, before the entry is told.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.front_camera")
    assert entity is not None
    stream = Stream(
        hass,
        "rtsp://example.invalid",
        {},
        MagicMock(),
        DynamicStreamSettings(preload_stream=True),
    )
    entity.stream = stream
    camera = mock_hikcamera.return_value
    [watch] = [
        call.args[0]
        for call in camera.add_update_callback.call_args_list
        if call.args[1] == f"{TEST_DEVICE_ID}.{STREAM_CREDENTIALS}"
    ]

    camera.stream_auth_failed = True
    with pytest.raises(HomeAssistantError, match="rejected the username or password"):
        await entity.async_camera_image()
    with patch.object(Stream, "_stop") as stop_worker:
        # pyHik calls its callbacks from the stream thread.
        await hass.async_add_executor_job(watch, "")
        await hass.async_block_till_done(wait_background_tasks=True)

    stop_worker.assert_awaited_once()
    assert entity.stream is None
    assert mock_config_entry.runtime_data.login_rejected
    assert await async_get_stream_source(hass, "camera.front_camera") is None
    camera.get_snapshot.assert_not_called()
    camera.get_stream_url.assert_not_called()
