"""Test Hikvision cameras."""

import asyncio
from collections.abc import Awaitable, Callable
import gc
import logging
import threading
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch
import weakref

from freezegun.api import FrozenDateTimeFactory
from pyhik.isapi import ISAPIAuthError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator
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
from homeassistant.components.hikvision import PLATFORMS, STREAM_CREDENTIALS
from homeassistant.components.hikvision.camera import (
    SOURCE_USERS_TIMEOUT,
    _async_retire_stream,
)
from homeassistant.components.hikvision.const import DOMAIN, SIGNAL_CREDENTIALS_REJECTED
from homeassistant.components.hikvision.coordinator import (
    SCAN_INTERVAL,
    STOP_RETRY_INTERVAL,
    async_mark_login_rejected,
)
from homeassistant.components.stream import (
    ATTR_ENDPOINTS,
    DOMAIN as STREAM_DOMAIN,
    HLS_PROVIDER,
    Stream,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STOP,
    SERVICE_TURN_OFF,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import DATA_DISPATCHER
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import (
    TEST_DEVICE_ID,
    TEST_DEVICE_NAME,
    TEST_HOST,
    TEST_PASSWORD,
    BlockingSnapshot,
)

CAMERA = "camera.front_camera"
SUBSTREAM = "camera.front_camera_substream"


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


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_main_stream_and_substream_share_one_snapshot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    blocking_snapshot: BlockingSnapshot,
) -> None:
    """Test a picture asked for while one is taken waits for it, and gets it.

    pyHik takes both from the main stream, and the camera refuses a second
    request while it answers one.
    """
    await setup_integration(hass, mock_config_entry)

    main = hass.async_create_task(async_get_image(hass, "camera.front_camera"))
    await blocking_snapshot.async_wait_started()
    sub = hass.async_create_task(async_get_image(hass, "camera.front_camera_substream"))
    await _async_let_it_wait()
    blocking_snapshot.release.set()

    assert (await main).content == b"picture 1"
    assert (await sub).content == b"picture 1"
    assert blocking_snapshot.taken == [1]

    # The next one is taken anew.
    await async_get_image(hass, "camera.front_camera_substream")
    assert blocking_snapshot.taken == [1, 1]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_the_substream_takes_a_snapshot_with_the_main_stream_disabled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the substream gets the picture of its channel on its own.

    The main stream's camera, disabled, is not added: it does not count as one the
    snapshot is still taken for.
    """
    await setup_integration(hass, mock_config_entry)
    entity_registry.async_update_entity(
        "camera.front_camera", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("camera.front_camera") is None
    mock_hikcamera.return_value.get_snapshot.reset_mock()

    image = await async_get_image(hass, "camera.front_camera_substream")

    assert image.content == b"fake_image_data"
    mock_hikcamera.return_value.get_snapshot.assert_called_once_with(1)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_each_channel_of_an_nvr_shares_only_its_own_snapshot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    blocking_snapshot: BlockingSnapshot,
) -> None:
    """Test the two cameras of a channel share its picture, and no other channel's."""
    mock_hikcamera.return_value.get_type = "NVR"
    await setup_integration(hass, mock_config_entry)

    mains = [
        hass.async_create_task(
            async_get_image(hass, f"camera.front_camera_channel_{n}")
        )
        for n in (1, 2)
    ]
    await blocking_snapshot.async_wait_started(2)
    subs = [
        hass.async_create_task(
            async_get_image(hass, f"camera.front_camera_channel_{n}_substream")
        )
        for n in (1, 2)
    ]
    await _async_let_it_wait()
    blocking_snapshot.release.set()

    for n, (main, sub) in enumerate(zip(mains, subs, strict=True), start=1):
        assert (await main).content == f"picture {n}".encode()
        assert (await sub).content == f"picture {n}".encode()
    assert sorted(blocking_snapshot.taken) == [1, 2]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_a_cancelled_snapshot_is_still_given_to_the_other_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    blocking_snapshot: BlockingSnapshot,
) -> None:
    """Test the camera that asked first can give up without failing the other."""
    await setup_integration(hass, mock_config_entry)

    main = hass.async_create_task(async_get_image(hass, "camera.front_camera"))
    await blocking_snapshot.async_wait_started()
    sub = hass.async_create_task(async_get_image(hass, "camera.front_camera_substream"))
    await _async_let_it_wait()
    main.cancel()
    blocking_snapshot.release.set()

    assert (await sub).content == b"picture 1"
    assert blocking_snapshot.taken == [1]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_a_snapshot_failing_after_a_cancel_goes_to_the_other_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    blocking_snapshot: BlockingSnapshot,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failure after the first caller gave up goes only to who still waits."""
    await setup_integration(hass, mock_config_entry)

    main = hass.async_create_task(async_get_image(hass, "camera.front_camera"))
    await blocking_snapshot.async_wait_started()
    sub = hass.async_create_task(async_get_image(hass, "camera.front_camera_substream"))
    await _async_let_it_wait()
    main.cancel()
    blocking_snapshot.error = ConnectionError("503")
    blocking_snapshot.release.set()

    with pytest.raises(HomeAssistantError, match="503"):
        await sub
    with pytest.raises(asyncio.CancelledError):
        await main
    await _async_check_the_next_picture_is_taken_anew(hass, blocking_snapshot, caplog)


async def test_a_snapshot_asked_for_as_the_last_one_ends_is_taken_anew(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    blocking_snapshot: BlockingSnapshot,
) -> None:
    """Test a picture asked for once the request ended gets a new one.

    Also before the request's own callbacks ran: its picture is from before the
    call, and its end must not let the new request be sent twice.
    """
    await setup_integration(hass, mock_config_entry)
    asked_again: list[asyncio.Task[Any]] = []
    create = hass.async_create_background_task

    def _ask_again(_request: asyncio.Task[Any]) -> None:
        # Added first, so it runs before the request's own callbacks.
        blocking_snapshot.release.clear()
        asked_again.append(
            hass.async_create_task(async_get_image(hass, "camera.front_camera"))
        )

    def _create(*args: Any, **kwargs: Any) -> asyncio.Task[Any]:
        request = create(*args, **kwargs)
        request.add_done_callback(_ask_again)
        return request

    with patch.object(hass, "async_create_background_task", _create):
        first = hass.async_create_task(async_get_image(hass, "camera.front_camera"))
        await blocking_snapshot.async_wait_started()
    blocking_snapshot.release.set()
    assert (await first).content == b"picture 1"
    await blocking_snapshot.async_wait_started(2)

    # The new request is the one still shared.
    third = hass.async_create_task(async_get_image(hass, "camera.front_camera"))
    await _async_let_it_wait()
    blocking_snapshot.release.set()

    assert (await asked_again[0]).content == b"picture 1"
    assert (await third).content == b"picture 1"
    assert blocking_snapshot.taken == [1, 1]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_a_snapshot_failing_after_every_camera_gave_up_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    blocking_snapshot: BlockingSnapshot,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failure nobody waits for any more is not reported."""
    await setup_integration(hass, mock_config_entry)

    main = hass.async_create_task(async_get_image(hass, "camera.front_camera"))
    await blocking_snapshot.async_wait_started()
    main.cancel()
    blocking_snapshot.error = ConnectionError("503")
    blocking_snapshot.release.set()

    with pytest.raises(asyncio.CancelledError):
        await main
    await _async_check_the_next_picture_is_taken_anew(hass, blocking_snapshot, caplog)


class _WatchedError(Exception):
    """An error a weak reference can watch, as a built-in one cannot."""


async def test_a_snapshot_that_ended_lets_its_answer_go(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a channel keeps nothing of the last answer once every camera got it.

    It would hold the picture, or the error, until the next request.
    """
    await setup_integration(hass, mock_config_entry)
    answers: list[weakref.ref[Exception]] = []

    def _get_snapshot(channel: int) -> bytes:
        # An error, which can be watched: a picture is bytes.
        error = _WatchedError("503")
        answers.append(weakref.ref(error))
        raise error

    mock_hikcamera.return_value.get_snapshot = _get_snapshot
    with pytest.raises(HomeAssistantError, match="503"):
        await async_get_image(hass, "camera.front_camera")
    await hass.async_block_till_done()
    gc.collect()

    assert [answer() for answer in answers] == [None]


async def test_a_snapshot_a_camera_gave_up_on_is_not_waited_for(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    blocking_snapshot: BlockingSnapshot,
) -> None:
    """Test a request left to a slow device does not hold what waits for the tasks.

    The camera that asked timed out: startup, or a test, would wait for the device.
    """
    await setup_integration(hass, mock_config_entry)
    main = hass.async_create_task(async_get_image(hass, "camera.front_camera"))
    await blocking_snapshot.async_wait_started()
    main.cancel()
    with pytest.raises(asyncio.CancelledError):
        await main

    async with asyncio.timeout(1):
        await hass.async_block_till_done()
    assert not blocking_snapshot.ended.is_set()

    blocking_snapshot.release.set()
    await blocking_snapshot.async_wait_ended()
    await hass.async_block_till_done(wait_background_tasks=True)


async def _async_check_the_next_picture_is_taken_anew(
    hass: HomeAssistant,
    blocking_snapshot: BlockingSnapshot,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Check the failed request ended unreported, and the next one is sent."""
    # The failed request has ended, and what follows it in the loop has run, before
    # the error is cleared: it must not succeed, nor be reused.
    await blocking_snapshot.async_wait_ended()
    await hass.async_block_till_done(wait_background_tasks=True)
    blocking_snapshot.error = None

    assert (await async_get_image(hass, "camera.front_camera")).content == b"picture 1"
    assert blocking_snapshot.taken == [1, 1]
    assert "Exception in callback" not in caplog.text
    assert "never retrieved" not in caplog.text
    assert "exception in shielded future" not in caplog.text


async def _async_let_it_wait() -> None:
    """Let a request that came second start waiting for the first."""
    for _ in range(10):
        await asyncio.sleep(0)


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


async def test_camera_ignores_update_queued_before_it_was_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a disabled camera does not write state from a late pyhik callback."""
    camera = mock_hikcamera.return_value
    await setup_integration(hass, mock_config_entry)

    # pyhik calls back from a copy of its callbacks, so one taken just before
    # the entity is disabled can still be called after it is removed.
    callback_func = camera.add_update_callback.call_args_list[0][0][0]
    entity_registry.async_update_entity(
        "camera.front_camera", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get("camera.front_camera") is None

    camera.stream_connected = False
    callback_func("stream disconnected")
    await hass.async_block_till_done()

    assert "is incorrectly being triggered for updates" not in caplog.text
    assert hass.states.get("camera.front_camera") is None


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
    provider = _SlowToUnregisterProvider()
    provider.release.set()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    assert provider.calls == [("register", entity)]
    preferences = DynamicStreamSettings(preload_stream=True)
    stream = Stream(hass, "rtsp://example.invalid", {}, MagicMock(), preferences)
    entity.stream = stream
    stream.add_provider("hls")
    camera = mock_hikcamera.return_value
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    workers: list[Any] = []
    started = threading.Event()

    def _run_worker(_stream: Stream, control: Any) -> None:
        workers.append(control)
        started.set()
        control.interrupt.wait(timeout=10)

    urls = camera.get_stream_url.call_count
    with patch.object(Stream, "_run_worker", _run_worker):
        await stream.start()
        assert await hass.async_add_executor_job(started.wait, 10)
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # Stream.stop() itself leaves the worker of a preloaded stream running.
    assert all(control.is_stopped for control in workers)
    assert not stream.outputs()
    assert entity.stream is None
    # The user's choice is kept for the next camera entity.
    assert preferences.preload_stream
    assert provider.calls[-1] == ("unregistered", entity)
    unregister()
    snapshots = camera.get_snapshot.call_count
    with pytest.raises(HomeAssistantError, match="rejected the username or password"):
        await entity.async_camera_image()
    assert await async_get_stream_source(hass, CAMERA) is None
    assert camera.get_snapshot.call_count == snapshots
    assert camera.get_stream_url.call_count == urls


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


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize("platforms", [PLATFORMS])
async def test_the_events_do_not_wait_for_the_webrtc_provider(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the event entities are set up while go2rtc is slow to register.

    The cameras wait for it: the events received meanwhile would be lost.
    """
    assert await async_setup_component(hass, "camera", {})
    provider = _SlowProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    try:
        async with asyncio.timeout(5):
            await provider.registering.wait()
        states = {
            entity_id: hass.states.get(entity_id)
            for entity_id in (
                "event.front_camera_motion",
                "binary_sensor.front_camera_motion",
            )
        }
    finally:
        provider.release.set()
        assert await setup
        unregister()

    assert None not in states.values()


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


class _FailingToUnregisterProvider(_SlowToUnregisterProvider):
    """A provider whose first unregistrations fail."""

    def __init__(self, failures: int) -> None:
        """Initialize the provider."""
        super().__init__()
        self.unregistering.set()
        self.failures = failures

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Fail the first times only."""
        if self.failures:
            self.failures -= 1
            raise HomeAssistantError("go2rtc is not answering")
        await super().async_unregister_camera(camera)


class _SharedServerProvider(_FailingToUnregisterProvider):
    """A provider of a go2rtc server, which a reload gives a new provider for."""

    def __init__(self, server: set[str], failures: int = 0) -> None:
        """Initialize the provider with the cameras its server has."""
        super().__init__(failures)
        self.server = server

    async def async_register_camera(self, camera: Camera) -> None:
        """Add the camera to the server."""
        await super().async_register_camera(camera)
        self.server.add(camera.entity_id)

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Take the camera from the server, whichever provider added it."""
        await super().async_unregister_camera(camera)
        self.server.discard(camera.entity_id)


class _FailingToRegisterAgainProvider(_FailingToUnregisterProvider):
    """A provider whose third registration fails, after failed unregistrations."""

    def __init__(self, failures: int) -> None:
        """Initialize the provider."""
        super().__init__(failures)
        self.registrations = 0

    async def async_register_camera(self, camera: Camera) -> None:
        """Fail the third time only."""
        self.registrations += 1
        if self.registrations == 3:
            raise HomeAssistantError("go2rtc is not answering")
        await super().async_register_camera(camera)


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    ("provider_class", "ticks"),
    [(_FailingToUnregisterProvider, 1), (_FailingToRegisterAgainProvider, 2)],
    ids=["unregistration", "registration"],
)
async def test_a_reload_s_failed_unregistration_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    provider_class: type[_FailingToUnregisterProvider],
    ticks: int,
) -> None:
    """Test the old camera's provider is told again, then the new camera again.

    Home Assistant's and the removal's unregistrations fail: go2rtc would go on
    preloading the old source. Told once it works, it stops the new camera's
    preloading too, which has the same ID: that one is registered again, until it
    works.
    """
    await setup_integration(hass, mock_config_entry)
    old = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    provider = provider_class(failures=2)
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    new = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert provider.calls == [("register", old), ("register", new)]
    for _ in range(ticks):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert provider.calls == [
        ("register", old),
        ("register", new),
        ("unregistered", old),
        ("register", new),
    ]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_failed_unregistration_after_a_rejection_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the provider is told again, until it takes it.

    Home Assistant forgets the provider all the same: go2rtc would keep preloading
    with the rejected password.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    # Home Assistant's, then the camera's first try.
    provider = _FailingToUnregisterProvider(failures=2)
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    async_mark_login_rejected(hass, mock_config_entry)
    await hass.async_block_till_done()
    assert entity.webrtc_provider is None
    assert provider.calls == [("register", entity)]

    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert provider.calls == [("register", entity), ("unregistered", entity)]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_removal_ends_the_tries_after_a_rejection(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the removal tells the provider, and the tries stop with it.

    The camera of a reload has the camera's ID with go2rtc.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _FailingToUnregisterProvider(failures=2)
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    async_mark_login_rejected(hass, mock_config_entry)
    await hass.async_block_till_done()

    await entity.async_remove()
    await hass.async_block_till_done()
    assert provider.calls == [("register", entity), ("unregistered", entity)]
    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert provider.calls == [("register", entity), ("unregistered", entity)]
    unregister()


class _PausedOfferProvider(_SlowToUnregisterProvider):
    """A provider whose offers get the source, then wait, as go2rtc's can.

    go2rtc asks for its streams before it opens the session of the offer.
    """

    def __init__(self) -> None:
        """Initialize the provider."""
        super().__init__()
        self.offered = asyncio.Event()
        self.unregistering.set()
        self.opened: list[str | None] = []

    async def async_handle_async_webrtc_offer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Open a session with the source the offer got, once released."""
        source = await camera.stream_source()
        self.offered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            # As go2rtc can, closing what the offer opened: it takes a while.
            for _ in range(10):
                await asyncio.sleep(0)
            self.calls.append(("ended", camera))
            raise
        self.opened.append(source)
        self.calls.append(("opened", camera))

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Let the offers go on, as go2rtc's would once it answers, then close."""
        self.release.set()
        # As go2rtc asks for its preloaded streams.
        for _ in range(5):
            await asyncio.sleep(0)
        await super().async_unregister_camera(camera)


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_ends_an_offer_that_has_the_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an offer under way opens no session with the rejected credentials.

    It got the source before the rejection: once it opened its session, after the
    unregistration, nothing would close it.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedOfferProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    assert entity.webrtc_provider is provider
    offer = hass.async_create_task(
        entity.async_handle_async_webrtc_offer("offer", "session", MagicMock())
    )
    await provider.offered.wait()

    async_mark_login_rejected(hass, mock_config_entry)
    await hass.async_block_till_done()
    provider.release.set()
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError):
        await offer
    assert provider.opened == []
    # Unregistered before the offer ends, and again after.
    assert provider.calls == [
        ("register", entity),
        ("unregistered", entity),
        ("ended", entity),
        ("unregistered", entity),
        ("unregistered", entity),
    ]
    assert entity.webrtc_provider is None
    unregister()


class _PausedPrefsProvider(_SlowToUnregisterProvider):
    """A provider whose preference updates get the source, then wait, as go2rtc's.

    go2rtc asks for its streams before it enables the preloading.
    """

    def __init__(self) -> None:
        """Initialize the provider."""
        super().__init__()
        self.updating = asyncio.Event()
        self.unregistering.set()

    async def async_on_camera_prefs_update(self, camera: Camera) -> None:
        """Enable the preloading with the source it got, once released."""
        await camera.stream_source()
        self.updating.set()
        await self.release.wait()
        self.calls.append(("preload", camera))


async def _async_update_prefs_while(
    hass: HomeAssistant,
    entity: Camera,
    provider: _PausedPrefsProvider,
    teardown: Callable[[], Awaitable[Any]],
    done: Callable[[], bool],
) -> None:
    """Change the preload preference, and tear the camera down while it waits.

    The update is let go once the teardown is done, or a while after it started:
    the teardown may wait for it.
    """
    # Called as Home Assistant calls it, on the provider.
    update = hass.async_create_task(provider.async_on_camera_prefs_update(entity))
    await provider.updating.wait()
    task = hass.async_create_task(teardown())
    for _ in range(50):
        if done():
            break
        await asyncio.sleep(0.01)
    provider.release.set()
    await task
    await update
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_waits_for_a_preference_update_that_has_the_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a preload enabled with the rejected credentials is undone.

    The update got the source before the rejection: the provider is told at once,
    not to keep its sessions meanwhile, and again once the update ends.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    async def _reject() -> None:
        async_mark_login_rejected(hass, mock_config_entry)
        await hass.async_block_till_done()

    await _async_update_prefs_while(
        hass,
        entity,
        provider,
        _reject,
        lambda: ("unregistered", entity) in provider.calls,
    )

    assert provider.calls == [
        ("register", entity),
        ("unregistered", entity),
        ("unregistered", entity),
        ("preload", entity),
        ("unregistered", entity),
    ]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reload_waits_for_a_preference_update_that_has_the_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a preference update of the old camera ends before the new one registers.

    It got the source with the settings the reload replaces: the registration of
    the new camera, after it, puts back the new source.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    await _async_update_prefs_while(
        hass,
        entity,
        provider,
        lambda: hass.config_entries.async_reload(mock_config_entry.entry_id),
        lambda: len([call for call in provider.calls if call[0] == "register"]) > 1,
    )

    reloaded = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert reloaded is not entity
    # Then told again, before the new one registers: go2rtc would keep the old
    # source and its preloading, and not take the new source.
    assert provider.calls[-2:] == [("unregistered", entity), ("register", reloaded)]
    assert provider.calls.index(("preload", entity)) < len(provider.calls) - 2
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_removal_undoes_a_preference_update_that_has_the_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a preload enabled as the camera is removed is undone, with no reload.

    Home Assistant unregisters the provider before the removal hooks, and forgets
    it: the update ends after that, and the camera, unloaded or disabled, would
    keep streaming.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    await _async_update_prefs_while(
        hass,
        entity,
        provider,
        lambda: hass.config_entries.async_unload(mock_config_entry.entry_id),
        lambda: False,
    )

    assert provider.calls == [
        ("register", entity),
        ("unregistered", entity),
        ("preload", entity),
        ("unregistered", entity),
    ]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_undoes_a_preference_update_that_outlasts_its_wait(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a preload enabled with the rejected credentials, late, is undone.

    The rejection stops waiting for the update, which got the source before it:
    the provider is told again once it ends.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    async def _reject() -> None:
        async_mark_login_rejected(hass, mock_config_entry)
        await hass.async_block_till_done()

    with patch("homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", 0.01):
        await _async_update_prefs_while(
            hass,
            entity,
            provider,
            _reject,
            lambda: ("unregistered", entity) in provider.calls,
        )

    assert provider.calls == [
        ("register", entity),
        ("unregistered", entity),
        ("unregistered", entity),
        ("preload", entity),
        ("unregistered", entity),
    ]
    assert entity.webrtc_provider is None
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_late_update_is_undone_before_the_camera_of_a_reload_registers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an update a rejection stopped waiting for is undone by the removal.

    The reauthentication reloads the entry while the update is still under way:
    undone after the new camera registered, it would stop its preloading.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    update = hass.async_create_task(provider.async_on_camera_prefs_update(entity))
    await provider.updating.wait()
    with patch("homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", 0.01):
        async_mark_login_rejected(hass, mock_config_entry)
        # Not till all is done: the update waits for the test.
        for _ in range(50):
            if ("unregistered", entity) in provider.calls:
                break
            await asyncio.sleep(0.01)
    assert provider.calls == [
        ("register", entity),
        ("unregistered", entity),
        ("unregistered", entity),
    ]
    reload = hass.async_create_task(
        hass.config_entries.async_reload(mock_config_entry.entry_id)
    )
    for _ in range(10):
        await asyncio.sleep(0.01)

    provider.release.set()
    await reload
    await update
    await hass.async_block_till_done()

    reloaded = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert reloaded is not entity
    # Told again once it ended, then by the removal, before the new one registers.
    assert provider.calls == [
        ("register", entity),
        ("unregistered", entity),
        ("unregistered", entity),
        ("preload", entity),
        ("unregistered", entity),
        ("unregistered", entity),
        ("register", reloaded),
    ]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_failed_setup_waits_once_for_the_users_of_its_cameras(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the clean-up of a failed setup shares one wait among its cameras.

    As an unload does: each camera would wait its own while, minutes on an NVR.
    """
    assert await async_setup_component(hass, "camera", {})
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    updates: list[asyncio.Task[None]] = []

    async def _fail_while_a_user_waits(*args: Any) -> None:
        entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
        updates.append(
            hass.async_create_task(provider.async_on_camera_prefs_update(entity))
        )
        await provider.updating.wait()
        raise ConfigEntryNotReady("failed")

    with (
        patch(
            "homeassistant.components.hikvision._async_setup_image_settings",
            _fail_while_a_user_waits,
        ),
        patch("homeassistant.components.hikvision.SOURCE_USERS_TIMEOUT", 0.01),
        patch("homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", 3600),
    ):
        mock_config_entry.add_to_hass(hass)
        async with asyncio.timeout(5):
            await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    provider.release.set()
    await updates[0]
    await hass.async_block_till_done()
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_that_waits_longer_than_a_reload_keeps_its_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the rejection's last unregistration leaves the camera of a reload.

    The removal waits less for the update than the rejection: the reload's camera,
    which has the same ID with go2rtc, is registered before the update ends.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    update = hass.async_create_task(provider.async_on_camera_prefs_update(entity))
    await provider.updating.wait()
    async_mark_login_rejected(hass, mock_config_entry)
    for _ in range(10):
        await asyncio.sleep(0)
    with patch("homeassistant.components.hikvision.SOURCE_USERS_TIMEOUT", 0.01):
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    reloaded = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert reloaded is not entity
    assert provider.calls[-1] == ("register", reloaded)

    provider.release.set()
    await update
    await hass.async_block_till_done()

    assert provider.calls[-1] == ("register", reloaded)
    unregister()


class _PrefsDuringUnregistrationProvider(_PausedPrefsProvider):
    """A provider whose first unregistration lets a preference update end.

    As go2rtc's, whose unregistration asks for the preloaded streams before the
    update enabled its preloading: it does not see it.
    """

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Let the update end while this one is under way."""
        first = not self.calls or self.calls[-1][0] != "unregistered"
        if first and not self.release.is_set():
            self.release.set()
            for _ in range(10):
                await asyncio.sleep(0)
        self.calls.append(("unregistered", camera))


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_preference_update_that_ends_during_the_unregistration_is_undone(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an update the rejection stopped waiting for, ending as it unregisters.

    The unregistration did not see the preloading it enabled: the provider is told
    again.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PrefsDuringUnregistrationProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    update = hass.async_create_task(provider.async_on_camera_prefs_update(entity))
    await provider.updating.wait()

    with patch("homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", 0.01):
        async_mark_login_rejected(hass, mock_config_entry)
        await update
        await hass.async_block_till_done()

    assert provider.calls == [
        ("register", entity),
        ("preload", entity),
        ("unregistered", entity),
        ("unregistered", entity),
        ("unregistered", entity),
    ]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reload_does_not_wait_for_what_created_the_stream(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a reload does not wait for a recording, which created the stream.

    It keeps its task for as long as it records. The stream is stopped with the
    camera.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    recording = asyncio.Event()

    async def _record() -> None:
        await entity.async_create_stream()
        await recording.wait()

    with patch(
        "homeassistant.components.camera.entity.create_stream", return_value=stream
    ):
        # Not one Home Assistant waits for: it waits for the test.
        record = asyncio.get_running_loop().create_task(_record())
        await _async_let_it_wait()
    assert entity.stream is stream

    with patch("homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", 3600):
        async with asyncio.timeout(5):
            await hass.config_entries.async_reload(mock_config_entry.entry_id)

    assert entity.stream is None
    recording.set()
    await record


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_source_user_that_waits_for_the_reload_does_not_hold_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a reload waits a while at most for what got the source.

    What got it here waits for the reload itself. Once it ends, what it did is
    undone, and the camera the reload added is registered again: it shares the
    camera's ID with go2rtc.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    async def _get_the_source_then_reload() -> None:
        assert await entity.stream_source()
        await hass.async_create_task(
            hass.config_entries.async_reload(mock_config_entry.entry_id)
        )

    with patch("homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", 0.01):
        async with asyncio.timeout(5):
            await hass.async_create_task(_get_the_source_then_reload())
        await hass.async_block_till_done()

    reloaded = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert reloaded is not entity
    assert provider.calls == [
        ("register", entity),
        ("unregistered", entity),
        ("unregistered", entity),
        ("register", reloaded),
        ("unregistered", entity),
        ("register", reloaded),
    ]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_failed_unload_leaves_the_cameras_their_wait(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the entry left loaded drops the unload's deadline.

    A camera removed later would otherwise find it past, and not wait at all.
    """
    await setup_integration(hass, mock_config_entry)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("platforms"),
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert mock_config_entry.runtime_data.source_users_deadline is None


@pytest.mark.usefixtures("mock_hikcamera", "entity_registry_enabled_by_default")
async def test_an_unload_waits_once_for_what_got_the_sources_of_its_cameras(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the cameras removed one after the other share one wait.

    Each waiting its own would hold the unload, and the later cameras with the old
    settings, that much longer.
    """
    await setup_integration(hass, mock_config_entry)
    component = hass.data[CAMERA_DATA_COMPONENT]
    cameras = [component.get_entity(CAMERA), component.get_entity(SUBSTREAM)]
    never = asyncio.Event()

    async def _use(camera: Camera) -> None:
        assert await camera.stream_source()
        await never.wait()

    # Not tasks Home Assistant waits for: they never end by themselves.
    users = [asyncio.create_task(_use(camera)) for camera in cameras if camera]
    assert len(users) == 2
    await asyncio.sleep(0)
    timeout = 0.3

    with (
        patch(
            "homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", timeout
        ),
        patch("homeassistant.components.hikvision.SOURCE_USERS_TIMEOUT", timeout),
    ):
        start = hass.loop.time()
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        elapsed = hass.loop.time() - start

    assert timeout <= elapsed < 1.6 * timeout
    for user in users:
        user.cancel()
    await asyncio.gather(*users, return_exceptions=True)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_late_update_is_undone_with_the_provider_it_got_the_source_from(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a provider replaced since an update got the source is told again too.

    The update still enables the preloading on it, with the rejected credentials.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    first = _PausedPrefsProvider()
    unregister_first = async_register_webrtc_provider(hass, first)
    await hass.async_block_till_done()
    # Not a task Home Assistant waits for: it waits for the release.
    update = asyncio.create_task(first.async_on_camera_prefs_update(entity))
    await first.updating.wait()
    # A refresh of the providers replaces it meanwhile.
    unregister_first()
    second = _SlowToUnregisterProvider()
    second.unregistering.set()
    unregister_second = async_register_webrtc_provider(hass, second)
    await hass.async_block_till_done()
    assert ("register", entity) in second.calls

    with patch("homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", 0.01):
        async_mark_login_rejected(hass, mock_config_entry)
        await hass.async_block_till_done()
        first.release.set()
        await update
        await hass.async_block_till_done()

    assert first.calls[-2:] == [("preload", entity), ("unregistered", entity)]
    unregister_second()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_update_ending_after_its_provider_went_is_undone_on_a_live_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a provider replaced since an update got the source is told again.

    The update enables the preloading on it after Home Assistant unregistered it:
    nothing else would stop it, not even a later rejection. As a reloaded go2rtc's,
    the new provider has the same server: the camera is registered with it again.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    first = _PausedPrefsProvider()
    unregister_first = async_register_webrtc_provider(hass, first)
    await hass.async_block_till_done()
    # Not a task Home Assistant waits for: it waits for the release.
    update = asyncio.create_task(first.async_on_camera_prefs_update(entity))
    await first.updating.wait()
    unregister_first()
    second = _SlowToUnregisterProvider()
    second.unregistering.set()
    # What the server is told, by either.
    second.calls = first.calls
    unregister_second = async_register_webrtc_provider(hass, second)
    await hass.async_block_till_done()

    first.release.set()
    await update
    await hass.async_block_till_done()

    assert first.calls[-3:] == [
        ("preload", entity),
        ("unregistered", entity),
        ("register", entity),
    ]
    unregister_second()


async def _async_reject(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    """Reject the entry's credentials, as the device does."""
    async_mark_login_rejected(hass, entry)
    return True


async def _async_unload(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    """Unload the entry; return whether it worked."""
    return await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "teardown",
    [
        pytest.param(_async_reject, id="rejection"),
        pytest.param(_async_unload, id="unload"),
    ],
)
async def test_an_update_ended_during_the_wait_is_undone_with_its_provider(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    teardown: Callable[[HomeAssistant, MockConfigEntry], Awaitable[bool]],
) -> None:
    """Test a provider replaced since an update got the source is told, in time.

    The update ends while the rejection, or the removal, waits for it: that then
    tells only the new provider, while the old one preloads the camera's source.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    first = _PausedPrefsProvider()
    unregister_first = async_register_webrtc_provider(hass, first)
    await hass.async_block_till_done()
    # Not a task Home Assistant waits for: it waits for the release.
    update = asyncio.create_task(first.async_on_camera_prefs_update(entity))
    await first.updating.wait()
    unregister_first()
    second = _SlowToUnregisterProvider()
    second.unregistering.set()
    unregister_second = async_register_webrtc_provider(hass, second)
    await hass.async_block_till_done()

    done = hass.async_create_task(teardown(hass, mock_config_entry))
    for _ in range(10):
        await asyncio.sleep(0)
    first.release.set()
    await update
    assert await done
    await hass.async_block_till_done()

    assert first.calls[-2:] == [("preload", entity), ("unregistered", entity)]
    assert ("unregistered", entity) in second.calls
    unregister_second()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_update_ended_while_a_new_provider_registers_is_undone(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an update that ends before the refresh assigns the new provider.

    The camera's provider is still the one the update got the source from: only
    once the refresh has assigned the new one is it known that the rejection tells
    that one, not the provider the update enabled the preloading on.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    first = _PausedPrefsProvider()
    unregister_first = async_register_webrtc_provider(hass, first)
    await hass.async_block_till_done()
    # Not a task Home Assistant waits for: it waits for the release.
    update = asyncio.create_task(first.async_on_camera_prefs_update(entity))
    await first.updating.wait()
    unregister_first()
    second = _SlowProvider()
    unregister_second = async_register_webrtc_provider(hass, second)
    await second.registering.wait()

    async_mark_login_rejected(hass, mock_config_entry)
    for _ in range(10):
        await asyncio.sleep(0)
    first.release.set()
    await update
    second.release.set()
    await hass.async_block_till_done()

    # Undone after: told again too, once the new provider replaced it.
    after = first.calls[first.calls.index(("preload", entity)) + 1 :]
    assert after
    assert set(after) == {("unregistered", entity)}
    assert second.calls[-1] == ("unregistered", entity)
    unregister_second()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_replaced_provider_that_failed_to_unregister_is_told_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the provider a refresh removed is unregistered, though it failed then.

    Home Assistant logs the failure, and goes on without it, or with a new one: the
    old one would keep preloading the stream with the camera's credentials.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    first = _FailingToUnregisterProvider(failures=1)
    unregister_first = async_register_webrtc_provider(hass, first)
    await hass.async_block_till_done()
    # Its unregistration fails: Home Assistant forgets it all the same. Told again,
    # with no provider to replace it.
    unregister_first()
    await hass.async_block_till_done()
    assert first.calls[-1] == ("unregistered", entity)

    second = _SlowToUnregisterProvider()
    # Its unregistration, at the end of the test, does not wait.
    second.release.set()
    unregister_second = async_register_webrtc_provider(hass, second)
    await hass.async_block_till_done()

    assert first.calls[-1] == ("unregistered", entity)
    assert second.calls[-1] == ("register", entity)
    unregister_second()


class _PausedBeforeSourceProvider(_SlowToUnregisterProvider):
    """A provider whose preference updates wait before they get the source.

    As go2rtc lists its preloaded streams first: it can be replaced meanwhile.
    """

    def __init__(self) -> None:
        """Initialize the provider."""
        super().__init__()
        self.updating = asyncio.Event()
        self.go_on = asyncio.Event()
        self.unregistering.set()

    async def async_on_camera_prefs_update(self, camera: Camera) -> None:
        """Get the source once let go, then enable the preloading with it."""
        self.updating.set()
        await self.go_on.wait()
        await camera.stream_source()
        self.calls.append(("preload", camera))


class _SourceReadingProvider(_SlowToUnregisterProvider):
    """A provider that reads the source when a camera is registered, as go2rtc."""

    def __init__(self) -> None:
        """Initialize the provider."""
        super().__init__()
        self.release.set()
        self.unregistering.set()

    async def async_register_camera(self, camera: Camera) -> None:
        """Register, with the camera's source."""
        await camera.stream_source()
        await super().async_register_camera(camera)


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize("replaced", [False, True], ids=["removed", "replaced"])
async def test_a_provider_changed_before_its_update_got_the_source_is_told(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    replaced: bool,
) -> None:
    """Test a provider removed or replaced while its update waited is told after.

    Home Assistant chose it before the update could wait: once the update ends,
    nothing else would tell it, and it would go on preloading.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedBeforeSourceProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    second = _SourceReadingProvider()

    await client.send_json_auto_id(
        {"type": "camera/update_prefs", "entity_id": CAMERA, "preload_stream": True}
    )
    await provider.updating.wait()
    # Removed, as when go2rtc is reloaded, and maybe replaced by the new one.
    unregister()
    unregister_second = [
        async_register_webrtc_provider(hass, second) for _ in range(replaced)
    ]
    await hass.async_block_till_done()
    assert entity.webrtc_provider is {True: second, False: None}[replaced]
    provider.go_on.set()
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()

    # Told at the removal, and again once the update enabled the preloading.
    assert provider.calls[-2:] == [("preload", entity), ("unregistered", entity)]
    for unregister_it in unregister_second:
        unregister_it()
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_registering_the_camera_again_does_not_start_over(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a provider registered again, which reads the source, is told it once.

    go2rtc reads the source of a camera registered with it. That registration
    is not a use of the source: its end would tell the providers again, and
    register the camera again, without end.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    first = _SourceReadingProvider()
    unregister_first = async_register_webrtc_provider(hass, first)
    await hass.async_block_till_done()
    unregister_first()
    second = _SourceReadingProvider()
    unregister_second = async_register_webrtc_provider(hass, second)
    await hass.async_block_till_done()
    registered = second.calls.count(("register", entity))

    # A use of the source, which ends: the replaced provider is told again.
    await hass.async_create_task(entity.stream_source())
    for _ in range(5):
        await hass.async_block_till_done()

    assert second.calls.count(("register", entity)) <= registered + 1
    unregister_second()
    await hass.async_block_till_done()


@pytest.mark.parametrize("failures", [1, 2], ids=["told_again", "told_later"])
@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reloaded_provider_keeps_the_camera_told_to_the_old_one(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    failures: int,
) -> None:
    """Test the camera stays registered with the server of a reloaded go2rtc.

    The old provider is told again the camera is unregistered, at once or later:
    the server takes it from the new provider too, which then preloads nothing.
    """
    await setup_integration(hass, mock_config_entry)
    server: set[str] = set()
    old = _SharedServerProvider(server, failures)
    unregister_old = async_register_webrtc_provider(hass, old)
    await hass.async_block_till_done()
    # go2rtc reloads: Home Assistant forgets the old provider, which failed.
    unregister_old()
    await hass.async_block_till_done()
    new = _SharedServerProvider(server)
    unregister_new = async_register_webrtc_provider(hass, new)
    await hass.async_block_till_done()
    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert old.calls[-1] == ("unregistered", ANY)
    assert server == {CAMERA}
    assert new.calls[-1] == ("register", ANY)
    unregister_new()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejected_camera_is_not_registered_again_with_a_reloaded_provider(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the old provider told later does not bring back a rejected camera."""
    await setup_integration(hass, mock_config_entry)
    server: set[str] = set()
    old = _SharedServerProvider(server, failures=2)
    unregister_old = async_register_webrtc_provider(hass, old)
    await hass.async_block_till_done()
    unregister_old()
    await hass.async_block_till_done()
    new = _SharedServerProvider(server)
    unregister_new = async_register_webrtc_provider(hass, new)
    await hass.async_block_till_done()
    async_mark_login_rejected(hass, mock_config_entry)
    await hass.async_block_till_done()

    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert old.calls[-1] == ("unregistered", ANY)
    assert not server
    unregister_new()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_provider_active_again_is_not_unregistered_by_the_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the retry of an old unregistration leaves the provider active again.

    It would end the camera's current registration: go2rtc would stop preloading,
    and close its WebRTC sessions.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    # Home Assistant's, then the camera's first try.
    provider = _FailingToUnregisterProvider(failures=2)
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    unregister()
    await hass.async_block_till_done()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    assert entity.webrtc_provider is provider

    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert provider.calls[-1] == ("register", entity)
    unregister()
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_provider_that_keeps_failing_is_logged_as_an_error_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the retries of a provider that stays away are only debugged.

    go2rtc can stay away for long: an error every 30 seconds would flood the log.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _FailingToUnregisterProvider(failures=4)
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    caplog.clear()
    # Home Assistant's own try, then this camera's.
    unregister()
    await hass.async_block_till_done()
    for _ in range(3):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert provider.calls[-1] == ("unregistered", entity)
    errors = [
        record
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and record.name.startswith("homeassistant.components.hikvision")
    ]
    assert len(errors) == 1


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_provider_that_failed_is_told_again_as_home_assistant_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failed unregistration is tried once more at the stop, before its retry.

    An external go2rtc server would go on preloading after Home Assistant exits,
    with credentials the device may have rejected.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _FailingToUnregisterProvider(failures=2)
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    # Home Assistant's own try, then this camera's.
    unregister()
    await hass.async_block_till_done()
    assert ("unregistered", entity) not in provider.calls

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert provider.calls[-1] == ("unregistered", entity)


@pytest.mark.usefixtures("mock_hikcamera")
async def test_no_provider_is_registered_again_as_home_assistant_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the stop's last unregistration registers no current provider after it.

    An external go2rtc server would preload again after Home Assistant exits.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    failing = _FailingToUnregisterProvider(failures=2)
    unregister_failing = async_register_webrtc_provider(hass, failing)
    await hass.async_block_till_done()
    unregister_failing()
    await hass.async_block_till_done()
    current = _SlowToUnregisterProvider()
    current.unregistering.set()
    async_register_webrtc_provider(hass, current)
    await hass.async_block_till_done()
    assert current.calls == [("register", entity)]

    hass.set_state(CoreState.stopping)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert failing.calls[-1] == ("unregistered", entity)
    assert current.calls == [("register", entity)]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_late_undo_reaches_the_camera_of_a_reload_renamed_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test what a camera did late is undone for its replacement, renamed since.

    go2rtc knows the camera by its unique ID, not its entity ID.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    async def _get_the_source_then_reload_and_rename() -> None:
        assert await entity.stream_source()
        await hass.async_create_task(
            hass.config_entries.async_reload(mock_config_entry.entry_id)
        )
        entity_registry.async_update_entity(CAMERA, new_entity_id="camera.renamed")
        await hass.async_block_till_done()

    with patch("homeassistant.components.hikvision.camera.SOURCE_USERS_TIMEOUT", 0.01):
        async with asyncio.timeout(5):
            await hass.async_create_task(_get_the_source_then_reload_and_rename())
        await hass.async_block_till_done()

    reloaded = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.renamed")
    assert reloaded is not None
    assert reloaded is not entity
    # Undone, then the camera that is live now registered again.
    assert provider.calls[-2:] == [("unregistered", entity), ("register", reloaded)]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_late_undo_reaches_the_camera_of_a_second_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test what a camera did late is undone for the camera that is live now.

    The camera of the first reload, chosen to register again, was removed by a
    second reload meanwhile: the camera of that one shares the ID with go2rtc, and
    is registered again instead.
    """
    await setup_integration(hass, mock_config_entry)
    first = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    provider = _PausedPrefsProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    second = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    third = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert len({id(first), id(second), id(third)}) == 3
    provider.calls.clear()

    # As the first camera's late undo, which chose the second one before it went.
    await second.async_register_again(first)

    assert provider.calls == [
        ("unregistered", first),
        ("unregistered", first),
        ("register", third),
    ]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reload_ends_an_offer_that_has_the_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an offer under way opens no session once the camera is removed.

    It got the source with the settings a reload replaces: the removal stops it
    before Home Assistant unregisters the provider, and waits for it to end.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedOfferProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    offer = hass.async_create_task(
        entity.async_handle_async_webrtc_offer("offer", "session", MagicMock())
    )
    await provider.offered.wait()

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    reloaded = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert reloaded is not entity
    # The client waiting for an answer is told.
    with pytest.raises(HomeAssistantError) as err:
        await offer
    assert err.value.translation_key == "webrtc_offer_stopped"
    assert provider.opened == []
    assert provider.calls.index(("ended", entity)) < provider.calls.index(
        ("register", reloaded)
    )
    unregister()


async def _async_leave_it(
    hass: HomeAssistant, entry: MockConfigEntry, offer: asyncio.Task[Any]
) -> None:
    """Leave the offer to the other cancellation."""


async def _async_camera_stops_it(
    hass: HomeAssistant, entry: MockConfigEntry, offer: asyncio.Task[Any]
) -> None:
    """Have the camera stop the offer first, as a rejection does."""
    async_mark_login_rejected(hass, entry)
    async with asyncio.timeout(5):
        while not offer.cancelling():
            await asyncio.sleep(0)


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "camera_step",
    [
        pytest.param(_async_leave_it, id="other_only"),
        pytest.param(_async_camera_stops_it, id="camera_too"),
    ],
)
async def test_an_offer_cancelled_by_another_is_not_reported_as_stopped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera_step: Callable[
        [HomeAssistant, MockConfigEntry, asyncio.Task[Any]], Awaitable[None]
    ],
) -> None:
    """Test an offer cancelled by something else stays cancelled.

    Also once the camera stopped it: the other cancellation is passed on.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _PausedOfferProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    offer = hass.async_create_task(
        entity.async_handle_async_webrtc_offer("offer", "session", MagicMock())
    )
    await provider.offered.wait()

    await camera_step(hass, mock_config_entry, offer)
    offer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await offer
    await hass.async_block_till_done()
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_stops_only_the_offers_of_the_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test what got the source for another use goes on after a rejection.

    Home Assistant preloads the streams of all cameras in one task: it gets this
    camera's source, then goes on with the next camera.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    next_camera = asyncio.Event()

    async def _preload() -> str | None:
        source = await entity.stream_source()
        await next_camera.wait()
        return source

    # Not one Home Assistant waits for: it waits for the test.
    preload = asyncio.get_running_loop().create_task(_preload())
    await asyncio.sleep(0)

    async_mark_login_rejected(hass, mock_config_entry)
    for _ in range(10):
        await asyncio.sleep(0)
    next_camera.set()
    await preload
    await hass.async_block_till_done()

    assert not preload.cancelled()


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
    # Home Assistant's own unregistration ends first, then the slow one, then the
    # removal's.
    assert provider.calls == [
        ("register", old),
        ("unregistered", old),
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
    assert provider.calls == [
        ("register", camera),
        ("unregistered", camera),
        ("unregistered", camera),
    ]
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
    assert provider.unregistered == [entity, entity]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_while_the_camera_is_added_unregisters_its_provider(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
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
    # The rejection does not wait for the addition that runs it.
    async with asyncio.timeout(SOURCE_USERS_TIMEOUT / 2):
        await setup
        await hass.async_block_till_done()

    # The setup stops: refused, nothing would run.
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    [entity] = provider.registered
    assert entity.webrtc_provider is None
    # At the rejection, missed otherwise, then by the removal of the failed setup.
    assert provider.unregistered == [entity] * 3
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


@pytest.mark.parametrize("by_the_stream", [False, True], ids=["worker", "stream"])
async def test_a_stream_made_before_a_rejection_is_not_given_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    by_the_stream: bool,
) -> None:
    """Test the stream is not given once a worker had the credentials rejected.

    Made before, it is not asked for its source again: a recording started before
    the retirement would start it with them. Also once the event stream had them
    rejected, before its callback told the entry.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    with patch(
        "homeassistant.components.camera.entity.create_stream", return_value=MagicMock()
    ):
        assert await entity.async_create_stream() is not None

        if by_the_stream:
            mock_hikcamera.return_value.stream_auth_failed = True
        else:
            mock_config_entry.runtime_data.rejected_in_a_worker = True

        assert await entity.async_create_stream() is None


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
    lock would make its second one after the stop, which starts nothing. A request
    for the stream's URL that waited the same way gives it a new token after the
    stop. No worker started after the rejection has the credentials, each is
    stopped, and the new token is cleared. A request that got the stream before
    starts nothing either once it is retired.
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
            await _playlist_request()
            await hass.async_block_till_done()
            running = [control for control, _ in workers if not control.is_stopped]
        finally:
            for control, _ in workers:
                control.stop()

    # The queued playlist request started one before the stop, and none after.
    assert len(workers) == 2
    assert workers[0][1] == SOURCE
    assert URL(workers[1][1]).user is None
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
async def test_a_stream_stopped_otherwise_can_start_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test only a retired stream refuses to start: other stops leave it usable."""
    await setup_integration(hass, mock_config_entry)
    workers: list[Any] = []

    def _run_worker(_stream: Stream, control: Any) -> None:
        workers.append(control)
        control.interrupt.wait(timeout=10)

    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    retired = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    with patch.object(Stream, "_run_worker", _run_worker):
        try:
            await _async_retire_stream(retired, [])
            await stream.start()
            await stream.stop()
            await stream.start()
            await retired.start()
            await hass.async_block_till_done()
        finally:
            for control in workers:
                control.stop()

    assert len(workers) == 2


class _LeakingProvider(_FailingToRegisterAgainProvider):
    """A provider whose errors give the stream source, as go2rtc's can."""

    def __init__(self, failures: int, failing: str) -> None:
        """Initialize the provider: what fails gives the source."""
        super().__init__(failures)
        self.failing = failing

    async def async_register_camera(self, camera: Camera) -> None:
        """Fail the third time only, giving the source."""
        try:
            await super().async_register_camera(camera)
        except HomeAssistantError as err:
            if self.failing == "register":
                raise HomeAssistantError(
                    f"rtsp://admin:{TEST_PASSWORD}@camera"
                ) from err
            raise

    async def async_unregister_camera(self, camera: Camera) -> None:
        """Fail the first times, the last one giving the source."""
        if self.failing == "unregister" and self.failures == 1:
            self.failures = 0
            raise RuntimeError(f"rtsp://admin:{TEST_PASSWORD}@camera")
        await super().async_unregister_camera(camera)


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize("failing", ["register", "unregister"])
async def test_a_provider_error_is_logged_without_its_message(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    failing: str,
) -> None:
    """Test an error of the WebRTC provider does not log the password it may hold.

    go2rtc's can give the stream source, with the credentials in it: as when a
    reload tells it again about the old camera, then the new one.
    """
    await setup_integration(hass, mock_config_entry)
    provider = _LeakingProvider(failures=2, failing=failing)
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    for _ in range(2):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert f"Error {failing}ing WebRTC provider for {CAMERA}" in caplog.text
    assert TEST_PASSWORD not in caplog.text
    unregister()


@pytest.mark.parametrize("platforms", [[Platform.CAMERA, Platform.SWITCH]])
async def test_a_snapshot_queued_behind_a_rejected_request_is_not_sent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 is marked by the worker that got it, before the loop records it.

    A snapshot a worker starts in between must not send the rejected password, nor
    a stream get it. The loop's record is held back to keep that moment open.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError("rejected", 401)
    get_snapshot = mock_hikcamera.return_value.get_snapshot
    get_snapshot.reset_mock()

    with patch(
        "homeassistant.components.hikvision.coordinator.async_mark_login_rejected"
    ):
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_OFF,
                {ATTR_ENTITY_ID: "switch.front_camera_highlight_compensation"},
                blocking=True,
            )
        with pytest.raises(HomeAssistantError):
            await async_get_image(hass, CAMERA)
        assert await async_get_stream_source(hass, CAMERA) is None

    get_snapshot.assert_not_called()


async def test_no_snapshot_is_sent_once_home_assistant_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a snapshot job that runs once Home Assistant stops sends nothing.

    The stop can cancel the request a camera waits for without stopping its worker:
    a second one, which the device refuses, is not sent.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    get_snapshot = mock_hikcamera.return_value.get_snapshot
    get_snapshot.reset_mock()

    hass.set_state(CoreState.stopping)
    try:
        assert await entity.async_camera_image() is None
    finally:
        hass.set_state(CoreState.running)

    get_snapshot.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_video_stop_that_failed_is_tried_again_by_the_removal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the removal after a rejection stops the video again, if that failed.

    It would otherwise only wait for the failed stop, and leave the worker running.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    # A retirement that succeeds stops the stream twice.
    stop = AsyncMock(side_effect=[RuntimeError("stuck")] * 3 + [None, None])

    with patch.object(stream, "stop", stop):
        async_mark_login_rejected(hass, mock_config_entry)
        await hass.async_block_till_done()
        # Started at once, then tried again by the rejection's own stop, twice.
        assert stop.await_count == 3

        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert stop.await_count == 5


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_video_stop_that_keeps_failing_is_tried_until_it_works(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a video stop that failed every time is tried again later, once at a time.

    The removal ends all the same: the worker would otherwise keep running.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    # The three tries of the rejection, those of the removal and the first one
    # later fail; a retirement that succeeds stops the stream twice.
    stop = AsyncMock(side_effect=[RuntimeError("stuck")] * 7 + [None, None])

    with patch.object(stream, "stop", stop):
        async_mark_login_rejected(hass, mock_config_entry)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert stop.await_count == 6

        # One try at a time.
        for stops in (7, 9, 9):
            freezer.tick(STOP_RETRY_INTERVAL)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            assert stop.await_count == stops


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_video_stop_tried_later_that_is_cancelled_is_started_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a later try of the video stop cancelled from within starts it again.

    As Home Assistant cancels executor jobs: the worker would keep running.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    # The tries of the rejection and of the removal fail, the first one later is
    # cancelled; a retirement that succeeds stops the stream twice.
    stop = AsyncMock(
        side_effect=[RuntimeError("stuck")] * 6 + [asyncio.CancelledError(), None, None]
    )

    with patch.object(stream, "stop", stop):
        async_mark_login_rejected(hass, mock_config_entry)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert stop.await_count == 6

        # Cancelled, then started again by the next try.
        for stops in (7, 9):
            freezer.tick(STOP_RETRY_INTERVAL)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            assert stop.await_count == stops


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_video_stop_that_fails_during_the_removal_is_tried_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the removal stops the video again if the stop it waits for fails.

    It would otherwise report the camera removed, and leave the worker running.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    stops = 0

    async def _stop() -> None:
        nonlocal stops
        stops += 1
        if stops == 1:
            # Fails once the removal waits for it.
            await asyncio.sleep(0)
            raise RuntimeError("stuck")

    with patch.object(stream, "stop", _stop):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    # The failed stop, then the two of a retirement that succeeds.
    assert stops == 3


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reload_ends_what_waits_for_a_segment(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test what waits for the next segment of the old stream does not wait for good.

    Stopping a stream drops its outputs without ending them: a recording waits for
    a segment that never comes.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    output = stream.add_provider("hls")
    waiting = hass.async_create_task(output.recv())
    await _async_let_it_wait()

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert waiting.done()
    assert not waiting.result()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_what_waits_after_a_late_segment_does_not_wait_for_good(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the outputs are ended again once the worker has joined.

    A segment the worker puts as it is stopped wakes what waits, which then waits
    for the next one: the stop dropped the outputs by then.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    output = stream.add_provider("hls")
    stop = stream.stop

    async def _stop_with_a_late_segment() -> None:
        await stop()
        output._async_put(MagicMock())

    with patch.object(stream, "stop", _stop_with_a_late_segment):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    waiting = hass.async_create_task(output.recv())
    await _async_let_it_wait()
    assert waiting.done()
    # Not kept once ended: their idle timers hold the stream.
    assert not entity._retired_outputs


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retirement_tried_again_ends_the_outputs_the_first_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a retirement that failed after its stop dropped the outputs ends them.

    The stop that is tried again no longer finds them on the stream.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    output = stream.add_provider("hls")
    stop = stream.stop
    stops = 0

    async def _stop_then_fail_once() -> None:
        nonlocal stops
        stops += 1
        await stop()
        if stops == 1:
            output._async_put(MagicMock())
            raise RuntimeError("stuck")

    with patch.object(stream, "stop", _stop_then_fail_once):
        # Tried again by the rejection's own wait for the stop.
        async_mark_login_rejected(hass, mock_config_entry)
        await hass.async_block_till_done()

    assert stops > 1
    waiting = hass.async_create_task(output.recv())
    await _async_let_it_wait()
    assert waiting.done()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_removal_stops_the_video_before_the_provider_is_unregistered(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the video is stopped as the removal starts.

    Home Assistant unregisters the provider before the removal hooks, which can
    take a while: the worker would keep using the credentials meanwhile.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _SlowToUnregisterProvider()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream

    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    await provider.unregistering.wait()
    stopped_while_unregistering = entity.stream is None
    provider.release.set()
    await unload

    assert stopped_while_unregistering
    assert URL(stream.source).user is None
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_unregisters_webrtc_even_if_the_video_stop_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test go2rtc is told even when stopping the video fails."""
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _SlowToUnregisterProvider()
    provider.unregistering.set()
    unregister = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream

    with patch.object(Stream, "stop", side_effect=RuntimeError("worker stuck")):
        async_mark_login_rejected(hass, mock_config_entry)
        await hass.async_block_till_done()

    assert provider.calls == [
        ("register", entity),
        ("unregistered", entity),
        ("unregistered", entity),
    ]
    assert entity.webrtc_provider is None
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_refresh_cancelled_while_a_provider_registers_still_assigns_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a refresh cancelled during the registration ends it, and keeps the provider.

    As a cancelled setup's: go2rtc may preload already, and the provider must be
    known to unregister it.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    provider = _SlowProvider()
    with patch.object(entity, "async_refresh_providers"):
        unregister = async_register_webrtc_provider(hass, provider)
    refresh = hass.async_create_task(entity.async_refresh_providers())
    await provider.registering.wait()

    refresh.cancel()
    await asyncio.sleep(0)
    provider.release.set()
    with pytest.raises(asyncio.CancelledError):
        await refresh

    assert entity.webrtc_provider is provider
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    # By Home Assistant, which knows it, then by the removal.
    assert provider.unregistered == [entity, entity]
    unregister()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_video_stop_cancelled_from_within_is_started_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a video stop that Home Assistant cancels from within is tried again.

    It cancels the executor jobs as it stops, such as the join of the worker,
    which would keep running.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream

    with patch.object(
        Stream, "stop", side_effect=[asyncio.CancelledError(), None, None]
    ) as stop:
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert stop.call_count == 3


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_cancelled_caller_waits_for_the_video_stop_it_starts_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a cancelled unload waits for the video stop started again.

    What cleans up after it must not end with the worker still running.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    entity.stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    stops: list[Stream] = []
    first, release = asyncio.Event(), asyncio.Event()

    async def _stop(stream: Stream) -> None:
        stops.append(stream)
        if len(stops) == 1:
            await first.wait()
            # Cancelled from within, as Home Assistant cancels its executor jobs.
            raise asyncio.CancelledError
        await release.wait()

    with patch.object(Stream, "stop", _stop):
        unload = hass.async_create_task(
            hass.config_entries.async_unload(mock_config_entry.entry_id)
        )
        async with asyncio.timeout(5):
            while not stops:
                await asyncio.sleep(0)
        unload.cancel()
        await asyncio.sleep(0)
        first.set()
        async with asyncio.timeout(5):
            while len(stops) < 2:
                await asyncio.sleep(0)
        for _ in range(10):
            await asyncio.sleep(0)
        still_waiting = not unload.done()
        release.set()
        await unload

    assert still_waiting


@pytest.mark.usefixtures("mock_hikcamera")
async def test_callers_of_a_video_stop_cancelled_from_within_start_it_again_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a rejection and an unload that wait for the stop wait for one retry.

    Each starting its own would retire the stream twice at once.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    stream = Stream(hass, SOURCE, {}, MagicMock(), DynamicStreamSettings())
    entity.stream = stream
    stops = 0
    first, release = asyncio.Event(), asyncio.Event()

    async def _stop() -> None:
        nonlocal stops
        stops += 1
        if stops == 1:
            await first.wait()
            # Cancelled from within, as Home Assistant cancels its executor jobs.
            raise asyncio.CancelledError
        await release.wait()

    with patch.object(stream, "stop", _stop):
        async_mark_login_rejected(hass, mock_config_entry)
        unload = hass.async_create_task(
            hass.config_entries.async_unload(mock_config_entry.entry_id)
        )
        for _ in range(10):
            await asyncio.sleep(0)
        first.set()
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        assert await unload
        await hass.async_block_till_done()

    # The cancelled one, then the two of one retirement started again.
    assert stops == 3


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


@pytest.mark.usefixtures("mock_hikcamera")
async def test_every_waiter_follows_a_video_stop_started_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test two that waited for a failed stop both wait for the one started again.

    The first to see it failed starts it again: the other must not return while
    that one still runs, or a reload could end with the old worker running.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    entity.stream = MagicMock()
    first = asyncio.Event()
    again = asyncio.Event()
    calls = 0

    async def _retire(stream: object, outputs: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            await first.wait()
            raise RuntimeError("stuck")
        await again.wait()

    with patch(
        "homeassistant.components.hikvision.camera._async_retire_stream", _retire
    ):
        waiters = [hass.async_create_task(entity._async_stop_video()) for _ in range(2)]
        await asyncio.sleep(0)
        first.set()
        for _ in range(20):
            await asyncio.sleep(0)
        assert calls == 2
        assert not any(waiter.done() for waiter in waiters)
        again.set()
        await asyncio.gather(*waiters)


@pytest.mark.usefixtures("mock_hikcamera")
async def test_the_provider_that_took_over_is_registered_again_after_the_old_one(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the camera is registered again with its provider once the old one let go.

    Two instances of go2rtc on one server share the camera's ID: unregistering it
    from the old one would stop the new one preloading it.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity(CAMERA)
    assert entity is not None
    first = _SlowToUnregisterProvider()
    first.release.set()
    unregister_first = async_register_webrtc_provider(hass, first)
    await hass.async_block_till_done()
    second = _SlowToUnregisterProvider()
    second.release.set()

    # Replaced before the camera refreshes its provider.
    unregister_first()
    unregister_second = async_register_webrtc_provider(hass, second)
    await hass.async_block_till_done()

    assert first.calls[-1] == ("unregistered", entity)
    assert second.calls[-1] == ("register", entity)
    assert second.calls.count(("register", entity)) == 2
    unregister_second()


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
