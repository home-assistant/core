"""Test Hikvision cameras."""

import asyncio
from collections.abc import Callable
import threading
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
from yarl import URL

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
from homeassistant.components.hikvision.const import DOMAIN, SIGNAL_CREDENTIALS_REJECTED
from homeassistant.components.hikvision.coordinator import (
    SCAN_INTERVAL,
    async_mark_login_rejected,
)
from homeassistant.components.stream import (
    ATTR_ENDPOINTS,
    DOMAIN as STREAM_DOMAIN,
    HLS_PROVIDER,
    Stream,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import DATA_DISPATCHER
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import TEST_DEVICE_ID, TEST_DEVICE_NAME, TEST_HOST

CAMERA = "camera.front_camera"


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

    state = hass.states.get(CAMERA)
    assert state is not None


async def test_camera_image(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test getting camera image."""
    await setup_integration(hass, mock_config_entry)

    image = await async_get_image(hass, CAMERA)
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
        await async_get_image(hass, CAMERA)


async def test_camera_stream_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test camera stream source URL."""
    await setup_integration(hass, mock_config_entry)

    stream_url = await async_get_stream_source(hass, CAMERA)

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
    assert hass.states.get(CAMERA) is not None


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

    state = hass.states.get(CAMERA)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    # pyhik notifies every registered callback when the stream drops
    camera.stream_connected = False
    callback_func = camera.add_update_callback.call_args_list[0][0][0]
    callback_func("stream disconnected")
    await hass.async_block_till_done()

    state = hass.states.get(CAMERA)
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

    entity_registry.async_remove(CAMERA)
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
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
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
    stop_worker.assert_awaited()
    assert entity.stream is None
    # The user's choice is kept for the next camera entity.
    assert preferences.preload_stream
    refresh_providers.assert_awaited_once()
    snapshots = camera.get_snapshot.call_count
    with pytest.raises(HomeAssistantError, match="rejected the username or password"):
        await entity.async_camera_image()
    assert await async_get_stream_source(hass, CAMERA) is None
    assert camera.get_snapshot.call_count == snapshots
    camera.get_stream_url.assert_not_called()


class _SlowProvider(CameraWebRTCProvider):
    """A WebRTC provider whose registration of a camera waits to be released."""

    def __init__(self) -> None:
        """Initialize the provider."""
        self.registering = asyncio.Event()
        self.release = asyncio.Event()
        self.registered: list[Camera] = []
        self.unregistered: list[Camera] = []
        self.calls: list[tuple[str, Camera]] = []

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
        self.registered.append(camera)
        self.calls.append(("register", camera))
        self.registering.set()
        await self.release.wait()

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Record the camera."""
        self.unregistered.append(camera)
        self.calls.append(("unregistered", camera))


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

    The rejection's unregistration is under way, slow. Home Assistant's removal of
    the old camera unregisters it again, at once; the removal then waits for the
    slow one, which would otherwise stop the new camera's preloading as it ends.
    """
    await setup_integration(hass, mock_config_entry)
    provider = _SlowToUnregisterProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    old = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert provider.calls == [("register", old)]

    async_mark_login_rejected(hass, mock_config_entry)
    await provider.unregistering.wait()
    reload = hass.async_create_task(
        hass.config_entries.async_reload(mock_config_entry.entry_id)
    )
    await asyncio.wait((reload,), timeout=0.1)
    # The reload waits for the old unregistration.
    assert not reload.done()
    provider.release.set()
    assert await reload
    await hass.async_block_till_done()

    new = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert new is not old
    # Home Assistant's own unregistration ends first, then the slow one.
    assert provider.calls == [
        ("register", old),
        ("unregistered", old),
        ("unregistered", old),
        ("register", new),
    ]
    assert new.webrtc_provider is provider
    unregister()


@pytest.fixture(params=[False, True], ids=["alone", "refresh_queued_behind"])
def queue_refresh(
    hass: HomeAssistant, request: pytest.FixtureRequest
) -> Callable[[Camera], None]:
    """Return what queues another refresh of a camera's providers, or nothing."""

    def _queue(camera: Camera) -> None:
        if request.param:
            hass.async_create_task(camera.async_refresh_providers())

    return _queue


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reload_while_a_provider_registers_waits_for_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    queue_refresh: Callable[[Camera], None],
) -> None:
    """Test a registration under way ends, undone, before the reload's camera starts.

    Home Assistant unregisters the provider of a camera it removes, but finds none
    while the registration is still under way. The removal waits for it, and it
    is undone once it ends: the new camera, which go2rtc knows by the same ID, is
    registered only after that. A refresh queued behind it registers nothing.
    """
    await setup_integration(hass, mock_config_entry)
    old = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert old is not None
    provider = _SlowProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await provider.registering.wait()
    queue_refresh(old)

    reload = hass.async_create_task(
        hass.config_entries.async_reload(mock_config_entry.entry_id)
    )
    await asyncio.wait((reload,), timeout=0.1)
    # The removal of the old camera waits for its registration.
    assert not reload.done()
    provider.release.set()
    assert await reload
    await hass.async_block_till_done()

    new = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert new is not old
    assert old.webrtc_provider is None
    assert provider.calls == [
        ("register", old),
        ("unregistered", old),
        ("register", new),
    ]
    assert new.webrtc_provider is provider
    unregister()


async def test_a_camera_removed_during_its_first_registration_keeps_none(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a camera removed while it is first registered ends with no provider.

    Home Assistant registers it before async_added_to_hass: the camera hears of
    the removal all the same, and undoes the registration once it ends.
    """
    assert await async_setup_component(hass, "camera", {})
    provider = _SlowProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await provider.registering.wait()
    [camera] = provider.registered

    removal = hass.async_create_task(camera.async_remove())
    await asyncio.sleep(0)
    provider.release.set()
    await removal
    await setup
    await hass.async_block_till_done()

    assert camera.webrtc_provider is None
    assert provider.calls == [("register", camera), ("unregistered", camera)]
    # Nothing is left subscribed: neither pyHik's callback, nor the rejections.
    calls = mock_hikcamera.return_value.add_update_callback.call_args_list
    assert not [call for call in calls if ".camera." in call.args[1]]
    signal = SIGNAL_CREDENTIALS_REJECTED.format(mock_config_entry.entry_id)
    assert not hass.data.get(DATA_DISPATCHER, {}).get(signal)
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
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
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

    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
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
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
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


SOURCE = "rtsp://user:secret@example.invalid:554/Streaming/Channels/101"


@pytest.mark.usefixtures("mock_hikcamera")
async def test_requests_during_a_rejection_never_send_the_password_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test requests that got the stream before the rejection cannot reuse it.

    A start that waits on the stream's lock, joining a worker that ended, makes a
    new one before the stop runs. An HLS playlist request starts the stream, then
    starts it again once it added its output: one whose first start waited on the
    lock makes its second one after the stop. A request for the stream's URL that
    waited the same way gives it a new token after the stop. No worker started
    after the rejection has the credentials, each is stopped, and the new token is
    cleared.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    workers: list[tuple[Any, str]] = []
    first_started = threading.Event()

    def _run_worker(stream: Stream, control: Any) -> None:
        workers.append((control, stream.source))
        first_started.set()
        control.interrupt.wait(timeout=10)

    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    lock = stream._start_stop_lock

    async def _playlist_request() -> None:
        # What StreamView.get and HlsPlaylistView.handle do.
        await stream.start()
        stream.add_provider(HLS_PROVIDER)
        await stream.start()

    async def _url_request() -> str:
        # What async_stream_endpoint_url does with the stream it got.
        stream.add_provider(HLS_PROVIDER)
        await stream.start()
        return stream.endpoint_url(HLS_PROVIDER)

    with (
        patch.object(Stream, "_run_worker", _run_worker),
        patch.object(entity, "async_refresh_providers"),
        # What the stream integration sets up, which needs PyAV.
        patch.dict(
            hass.data,
            {STREAM_DOMAIN: {ATTR_ENDPOINTS: {HLS_PROVIDER: "/api/hls/{}/m.m3u8"}}},
        ),
    ):
        try:
            await stream.start()
            # The worker's thread runs on its own: until it has started.
            assert await hass.async_add_executor_job(first_started.wait, 10)
            # Held as a start that joins an ended worker holds it.
            await lock.acquire()
            playlist = hass.async_create_task(_playlist_request())
            url = hass.async_create_task(_url_request())
            await asyncio.sleep(0)
            # The worker ended: the first start queued joins it, then makes another.
            workers[0][0].stop()
            async_mark_login_rejected(hass, mock_config_entry)
            await asyncio.sleep(0)
            lock.release()
            await playlist
            assert await url
            await hass.async_block_till_done()
            running = [control for control, _ in workers if not control.is_stopped]
        finally:
            for control, _ in workers:
                control.stop()

    # The queued playlist request started one before the stop, and one after.
    assert len(workers) == 3
    assert workers[0][1] == SOURCE
    assert [URL(source).user for _, source in workers[1:]] == [None, None]
    assert not running
    assert stream.access_token is None


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reload_stops_a_preloaded_stream(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the old camera's preloaded stream does not outlive it.

    Home Assistant only unregisters the camera's WebRTC provider when it removes
    it: the worker would keep using settings that a reload, as reconfiguring
    does, may have replaced.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    workers: list[Any] = []

    def _run_worker(_stream: Stream, control: Any) -> None:
        workers.append(control)
        control.interrupt.wait(timeout=10)

    preferences = DynamicStreamSettings(preload_stream=True)
    stream = Stream(hass, SOURCE, {}, MagicMock(), preferences)
    entity.stream = stream
    with patch.object(Stream, "_run_worker", _run_worker):
        try:
            await stream.start()
            await hass.config_entries.async_reload(mock_config_entry.entry_id)
            await hass.async_block_till_done()
            running = [control for control in workers if not control.is_stopped]
        finally:
            for control in workers:
                control.stop()

    assert len(workers) == 1
    assert not running
    assert URL(stream.source).user is None
    # The user's choice is kept for the next camera entity.
    assert preferences.preload_stream


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_removal_waits_for_the_video_stop_of_a_rejection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera removed while a rejection stops its video waits for that stop.

    The rejection takes the stream from the camera before it waits for the stream's
    lock: a removal that did not wait would end with the old worker still running.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    workers: list[Any] = []

    def _run_worker(_stream: Stream, control: Any) -> None:
        workers.append(control)
        control.interrupt.wait(timeout=10)

    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    lock = stream._start_stop_lock
    with (
        patch.object(Stream, "_run_worker", _run_worker),
        patch.object(entity, "async_refresh_providers"),
    ):
        try:
            await stream.start()
            await lock.acquire()
            async_mark_login_rejected(hass, mock_config_entry)
            await asyncio.sleep(0)
            assert entity.stream is None
            removal = hass.async_create_task(entity.async_remove())
            for _ in range(5):
                await asyncio.sleep(0)
            assert not removal.done()
            lock.release()
            await removal
            running = [control for control in workers if not control.is_stopped]
        finally:
            for control in workers:
                control.stop()

    assert len(workers) == 1
    assert not running


async def test_a_snapshot_waiting_for_a_worker_is_not_sent_once_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a snapshot queued before the camera was removed is not sent.

    A reload with new settings removes it without rejecting the credentials: the
    old client has the settings the entry no longer has.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    add_executor_job = hass.async_add_executor_job

    def _removed_while_queued(target: Any, *args: Any) -> Any:
        async def _run() -> Any:
            await entity.async_remove()
            return await add_executor_job(target, *args)

        return hass.async_create_task(_run())

    with patch.object(
        hass, "async_add_executor_job", side_effect=_removed_while_queued
    ):
        assert await entity.async_camera_image() is None

    mock_hikcamera.return_value.get_snapshot.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_unregisters_webrtc_while_the_video_stop_waits(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test go2rtc is told at once, not after the HLS worker has stopped.

    Stopping the worker can wait on the stream's lock: the WebRTC sessions would
    keep the rejected credentials meanwhile.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    workers: list[Any] = []
    started = threading.Event()

    def _run_worker(_stream: Stream, control: Any) -> None:
        workers.append(control)
        started.set()
        control.interrupt.wait(timeout=10)

    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    lock = stream._start_stop_lock
    with (
        patch.object(Stream, "_run_worker", _run_worker),
        patch.object(entity, "async_refresh_providers") as refresh,
    ):
        await stream.start()
        # The worker's thread runs on its own: until it has started.
        assert await hass.async_add_executor_job(started.wait, 10)
        await lock.acquire()
        try:
            async_mark_login_rejected(hass, mock_config_entry)
            for _ in range(5):
                await asyncio.sleep(0)
            refreshed_while_waiting = refresh.await_count
            stopped_while_waiting = workers[0].is_stopped
        finally:
            lock.release()
            await hass.async_block_till_done()
            running = [control for control in workers if not control.is_stopped]
            for control in workers:
                control.stop()

    assert refreshed_while_waiting == 1
    assert not stopped_while_waiting
    assert not running


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_takes_the_credentials_out_before_it_yields(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the stream's source loses the credentials as the rejection is signalled.

    A start of the stream that was about to make a worker, its wait for the old one
    already over, runs at the next turn of the loop: it must not find them.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream

    with patch.object(entity, "async_refresh_providers"):
        async_mark_login_rejected(hass, mock_config_entry)
        source = stream.source
        await hass.async_block_till_done()

    assert URL(source).user is None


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

    stop_worker.assert_awaited()
    assert entity.stream is None
    assert mock_config_entry.runtime_data.login_rejected
    assert await async_get_stream_source(hass, "camera.front_camera") is None
    camera.get_snapshot.assert_not_called()
    camera.get_stream_url.assert_not_called()
