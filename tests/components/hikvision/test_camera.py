"""Test Hikvision cameras."""

import asyncio
import gc
from typing import Any
from unittest.mock import MagicMock, patch
import weakref

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.camera import async_get_image, async_get_stream_source
from homeassistant.components.hikvision.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration
from .conftest import TEST_DEVICE_ID, TEST_DEVICE_NAME, TEST_HOST, BlockingSnapshot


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
