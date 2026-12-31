"""Test Hikvision cameras."""

from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
import requests
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.camera import (
    CameraState,
    async_get_image,
    async_get_stream_source,
    async_request_stream,
)
from homeassistant.components.hikvision.const import DOMAIN
from homeassistant.components.hikvision.coordinator import (
    AUTH_FAILED_RETRY_SECONDS,
    REFRESH_DELAY_SECONDS,
    SCAN_INTERVAL,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration
from .conftest import (
    TEST_DEVICE_FIRMWARE_VERSION,
    TEST_DEVICE_ID,
    TEST_DEVICE_MAC_ADDRESS,
    TEST_DEVICE_MODEL,
    TEST_DEVICE_NAME,
    TEST_DEVICE_SERIAL_NUMBER,
    TEST_HOST,
)


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to load during test."""
    return [Platform.CAMERA]


async def notify_stream(
    hass: HomeAssistant, camera: MagicMock, *, connected: bool
) -> None:
    """Connect or drop the event stream; a drop queues a check of the device."""
    camera.stream_connected = connected
    # pyhik notifies every registered callback when the stream connects or drops
    for call in camera.add_update_callback.call_args_list:
        call.args[0]("stream connected" if connected else "stream disconnected")
    await hass.async_block_till_done()


async def drop_event_stream(
    hass: HomeAssistant, camera: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Drop the event stream and wait for the check of the device."""
    await notify_stream(hass, camera, connected=False)
    freezer.tick(REFRESH_DELAY_SECONDS + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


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
    assert device_entry.model == TEST_DEVICE_MODEL
    assert device_entry.serial_number == TEST_DEVICE_SERIAL_NUMBER
    assert device_entry.sw_version == TEST_DEVICE_FIRMWARE_VERSION
    assert device_entry.connections == {
        (dr.CONNECTION_NETWORK_MAC, TEST_DEVICE_MAC_ADDRESS.lower())
    }


async def test_camera_device_info_preserves_serial_when_omitted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a missing cached serial preserves the existing serial."""
    mock_hikcamera.return_value.serial_number = ""
    mock_config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
        serial_number=TEST_DEVICE_SERIAL_NUMBER,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry.serial_number == TEST_DEVICE_SERIAL_NUMBER


async def test_camera_device_info_preserves_firmware_when_omitted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a missing cached firmware version preserves the existing version."""
    mock_hikcamera.return_value.firmware_version = ""
    mock_config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
        sw_version=TEST_DEVICE_FIRMWARE_VERSION,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry.sw_version == TEST_DEVICE_FIRMWARE_VERSION


async def test_camera_device_info_without_optional_metadata(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device info when optional cached metadata is missing."""
    camera = mock_hikcamera.return_value
    camera.device_model = ""
    camera.firmware_version = ""
    camera.serial_number = ""
    camera.mac_address = ""

    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry.model == "Camera"
    assert device_entry.sw_version is None
    assert device_entry.serial_number is None
    assert not device_entry.connections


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


@pytest.mark.parametrize(
    ("device_info", "expected_state"),
    [
        pytest.param([{"model": "DVR"}], CameraState.IDLE, id="device_answers"),
        pytest.param([None], STATE_UNAVAILABLE, id="no_answer"),
        pytest.param(
            requests.exceptions.ConnectionError,
            STATE_UNAVAILABLE,
            id="connection_error",
        ),
    ],
)
async def test_camera_availability_when_stream_disconnected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
    device_info: list[dict[str, str] | None] | type[Exception],
    expected_state: str,
) -> None:
    """Test the camera only goes unavailable if the device stops answering."""
    camera = mock_hikcamera.return_value
    await setup_integration(hass, mock_config_entry)

    camera.get_device_info.assert_not_called()
    assert (state := hass.states.get("camera.front_camera"))
    assert state.state == CameraState.IDLE

    camera.get_device_info.side_effect = device_info
    await drop_event_stream(hass, camera, freezer)

    camera.get_device_info.assert_called_once_with()
    assert (state := hass.states.get("camera.front_camera"))
    assert state.state == expected_state


async def test_camera_recovers_while_stream_stays_disconnected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the camera follows the device while the event stream is refused."""
    camera = mock_hikcamera.return_value
    camera.stream_connected = False
    await setup_integration(hass, mock_config_entry)

    for device_info, expected_state in (
        (None, STATE_UNAVAILABLE),
        ({"model": "DVR"}, CameraState.IDLE),
    ):
        camera.get_device_info.return_value = device_info
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert (state := hass.states.get("camera.front_camera"))
        assert state.state == expected_state


async def test_rejected_credentials_are_retried_slowly(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rejected credentials are not retried at the normal pace."""
    camera = mock_hikcamera.return_value
    await setup_integration(hass, mock_config_entry)

    camera.get_device_info.return_value = None
    camera.auth_failed = True
    await drop_event_stream(hass, camera, freezer)

    camera.get_device_info.assert_called_once_with()
    assert (state := hass.states.get("camera.front_camera"))
    assert state.state == STATE_UNAVAILABLE

    # pyhik also notifies when it gives up on the credentials
    await drop_event_stream(hass, camera, freezer)
    camera.get_device_info.assert_called_once_with()
    assert (state := hass.states.get("camera.front_camera"))
    assert state.state == STATE_UNAVAILABLE

    freezer.tick(AUTH_FAILED_RETRY_SECONDS - 60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    camera.get_device_info.assert_called_once_with()

    camera.get_device_info.return_value = {"model": "DVR"}
    camera.auth_failed = False
    freezer.tick(120)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert camera.get_device_info.call_count == 2
    assert (state := hass.states.get("camera.front_camera"))
    assert state.state == CameraState.IDLE


async def test_reconnected_stream_ends_the_credentials_wait(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a drop after a reconnect is checked without the credentials wait."""
    camera = mock_hikcamera.return_value
    await setup_integration(hass, mock_config_entry)

    camera.get_device_info.return_value = None
    camera.auth_failed = True
    await drop_event_stream(hass, camera, freezer)
    camera.get_device_info.assert_called_once_with()

    camera.get_device_info.return_value = {"model": "DVR"}
    camera.auth_failed = False
    await notify_stream(hass, camera, connected=True)
    camera.get_device_info.assert_called_once_with()

    await drop_event_stream(hass, camera, freezer)
    assert camera.get_device_info.call_count == 2
    assert (state := hass.states.get("camera.front_camera"))
    assert state.state == CameraState.IDLE


@pytest.mark.parametrize("amount_of_channels", [2])
async def test_one_check_for_all_cameras(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test all cameras of a device share one check when the stream drops."""
    camera = mock_hik_nvr.return_value
    await setup_integration(hass, mock_config_entry)
    assert camera.add_update_callback.call_count == 2

    await drop_event_stream(hass, camera, freezer)

    camera.get_device_info.assert_called_once_with()


async def test_no_check_at_shutdown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test neither a queued check nor a new one runs at shutdown."""
    camera = mock_hikcamera.return_value
    await setup_integration(hass, mock_config_entry)

    await notify_stream(hass, camera, connected=False)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    camera.disconnect.assert_called_once_with()

    # Disconnecting reports the stream as down as well
    await drop_event_stream(hass, camera, freezer)

    camera.get_device_info.assert_not_called()


async def test_failed_video_stream_is_not_hidden(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a reachable device does not hide a video stream that has failed."""
    camera = mock_hikcamera.return_value
    await setup_integration(hass, mock_config_entry)
    video_stream = MagicMock(start=AsyncMock(), available=True)
    with patch(
        "homeassistant.components.camera.entity.create_stream",
        return_value=video_stream,
    ):
        await async_request_stream(hass, "camera.front_camera", "hls")

    await drop_event_stream(hass, camera, freezer)
    assert (state := hass.states.get("camera.front_camera"))
    assert state.state != STATE_UNAVAILABLE

    video_stream.available = False
    video_stream.set_update_callback.call_args.args[0]()
    assert (state := hass.states.get("camera.front_camera"))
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
