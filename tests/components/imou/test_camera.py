"""Tests for Imou camera platform."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyimouapi.const import PARAM_HD, PARAM_MOTION_DETECT, PARAM_STATE
from pyimouapi.exceptions import ImouException, InvalidAppIdOrSecretException
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.camera import (
    async_get_image,
    async_get_stream_source,
    get_camera_from_entity_id,
)
from homeassistant.components.imou.camera import (
    CAMERA_STREAM_RESOLUTION_SD,
    PYIMOUAPI_LIVE_PROTOCOL,
    PYIMOUAPI_SNAPSHOT_WAIT_SECONDS,
    STREAM_IDLE_CHECK,
    STREAM_IDLE_MAX_RESCHEDULES,
)
from homeassistant.components.imou.const import PARAM_HEADER_DETECT
from homeassistant.components.imou.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_VERIFY_SSL, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import create_online_device

TEST_STREAM_URL = "rtsp://example.com/live"
TEST_IMAGE_BYTES = b"fake-image-bytes"


def _idle_stream_mock(*, preload_stream: bool = False) -> MagicMock:
    """Stream mock for idle-drop tests with preload_stream disabled by default."""
    stream = MagicMock()
    stream.outputs.return_value = {}
    stream.stop = AsyncMock()
    stream.set_update_callback = MagicMock()
    stream.dynamic_stream_settings = MagicMock(preload_stream=preload_stream)
    return stream


def _stream_output_mock(*, has_segment: bool) -> MagicMock:
    """HLS output mock that does or does not yet have an MPEG segment."""
    output = MagicMock()
    output.last_segment = object() if has_segment else None
    return output


def _camera_entity_id(
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    *,
    device_key: str = "d1_1",
    camera_key: str = "camera_sd",
) -> str:
    """Return the entity id for a channel camera."""
    entry = next(
        registry_entry
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if registry_entry.unique_id == f"{device_key}${camera_key}"
    )
    return entry.entity_id


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.parametrize("platforms", [[Platform.CAMERA]], indirect=True)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_camera_access_token",
    "init_integration",
)
async def test_camera_entities_snapshot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Snapshot camera entities and states for a channel device."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_no_camera_without_channel(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Devices without a channel do not get a camera entity."""
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert not any(entry.domain == "camera" for entry in entries)


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.parametrize("platforms", [[Platform.CAMERA]], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_live_view_hd_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Live view HD is disabled by default; SD stays enabled."""
    sd_entry = entity_registry.async_get(
        _camera_entity_id(entity_registry, mock_config_entry, camera_key="camera_sd")
    )
    hd_entry = entity_registry.async_get(
        _camera_entity_id(entity_registry, mock_config_entry, camera_key="camera_hd")
    )
    assert sd_entry is not None and not sd_entry.disabled
    assert hd_entry is not None and hd_entry.disabled


@pytest.mark.parametrize(
    ("camera_key", "expected_resolution"),
    [
        ("camera_sd", CAMERA_STREAM_RESOLUTION_SD),
        ("camera_hd", PARAM_HD),
    ],
)
@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_camera_stream_source(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
    camera_key: str,
    expected_resolution: str,
) -> None:
    """Fetching stream source calls the vendor library with the entity resolution."""
    mock_imou_ha_device_manager.async_get_device_stream.return_value = TEST_STREAM_URL

    entity_id = _camera_entity_id(
        entity_registry, mock_config_entry, camera_key=camera_key
    )
    stream_source = await async_get_stream_source(hass, entity_id)

    assert stream_source == TEST_STREAM_URL
    mock_imou_ha_device_manager.async_get_device_stream.assert_awaited_once()
    call = mock_imou_ha_device_manager.async_get_device_stream.await_args
    assert call is not None
    assert call.args[1] == expected_resolution
    assert call.args[2] == PYIMOUAPI_LIVE_PROTOCOL
    assert PYIMOUAPI_LIVE_PROTOCOL == "http"


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_camera_disables_stream_ssl_verification(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Cloud HLS segment hosts present a certificate ffmpeg rejects."""
    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    camera = get_camera_from_entity_id(hass, entity_id)

    assert camera.stream_options[CONF_VERIFY_SSL] is False


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_idle_stream_is_dropped_so_the_next_open_fetches_again(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """After nobody is pulling, drop the Stream so the next open is a new ticket."""
    first_url = "rtsp://example.com/live1"
    second_url = "rtsp://example.com/live2"
    mock_imou_ha_device_manager.async_get_device_stream.side_effect = [
        first_url,
        second_url,
    ]
    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    camera = get_camera_from_entity_id(hass, entity_id)

    first_stream = _idle_stream_mock()
    second_stream = _idle_stream_mock()

    with patch(
        "homeassistant.components.camera.entity.create_stream",
        side_effect=[first_stream, second_stream],
    ) as create_stream:
        assert await camera.async_create_stream() is first_stream
        assert create_stream.call_args.args[1] == first_url
        assert mock_imou_ha_device_manager.async_get_device_stream.await_count == 1

        # Cached path: still the same Stream, no second ticket.
        assert await camera.async_create_stream() is first_stream
        assert create_stream.call_count == 1

        async_fire_time_changed(
            hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
        )
        await hass.async_block_till_done()

        first_stream.stop.assert_awaited_once()
        assert camera.stream is None

        assert await camera.async_create_stream() is second_stream
        assert create_stream.call_args.args[1] == second_url
        assert mock_imou_ha_device_manager.async_get_device_stream.await_count == 2
        assert create_stream.call_count == 2


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_hls_stream_stays_cached_when_idle(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """HLS addresses do not expire, so leaving the live view keeps the Stream."""
    hls_url = "http://cdn.example/live.m3u8"
    mock_imou_ha_device_manager.async_get_device_stream.return_value = hls_url
    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    camera = get_camera_from_entity_id(hass, entity_id)
    stream = _idle_stream_mock()

    with patch(
        "homeassistant.components.camera.entity.create_stream",
        return_value=stream,
    ) as create_stream:
        assert await camera.async_create_stream() is stream
        assert create_stream.call_args.args[1] == hls_url

        async_fire_time_changed(
            hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
        )
        await hass.async_block_till_done()

        stream.stop.assert_not_awaited()
        assert camera.stream is stream
        assert await camera.async_create_stream() is stream
        assert create_stream.call_count == 1
        assert mock_imou_ha_device_manager.async_get_device_stream.await_count == 1


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_watching_keeps_the_cached_stream(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An active pull keeps the ticket; swapping it would cut the picture."""
    mock_imou_ha_device_manager.async_get_device_stream.return_value = TEST_STREAM_URL
    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    camera = get_camera_from_entity_id(hass, entity_id)
    stream = _idle_stream_mock()
    stream.outputs.return_value = {"hls": _stream_output_mock(has_segment=True)}
    camera.stream = stream

    await async_get_stream_source(hass, entity_id)
    async_fire_time_changed(
        hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
    )
    await hass.async_block_till_done()

    stream.stop.assert_not_awaited()
    assert camera.stream is stream


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_healthy_playback_is_not_dropped_past_startup_timeout(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Outputs that already produce segments are not capped by the startup reschedule limit."""
    mock_imou_ha_device_manager.async_get_device_stream.return_value = TEST_STREAM_URL
    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    camera = get_camera_from_entity_id(hass, entity_id)
    stream = _idle_stream_mock()
    stream.outputs.return_value = {"hls": _stream_output_mock(has_segment=True)}
    camera.stream = stream

    await async_get_stream_source(hass, entity_id)
    for _ in range(STREAM_IDLE_MAX_RESCHEDULES + 2):
        async_fire_time_changed(
            hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
        )
        await hass.async_block_till_done()

    stream.stop.assert_not_awaited()
    assert camera.stream is stream


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_active_stream_is_dropped_after_viewer_leaves(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """When outputs go idle, the stream is dropped so the next open uses a new ticket."""
    first_url = "rtsp://example.com/live1"
    second_url = "rtsp://example.com/live2"
    mock_imou_ha_device_manager.async_get_device_stream.side_effect = [
        first_url,
        second_url,
    ]
    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    camera = get_camera_from_entity_id(hass, entity_id)
    stream = _idle_stream_mock()
    stream.outputs.side_effect = [
        {"hls": _stream_output_mock(has_segment=True)},
        {},
    ]
    camera.stream = stream

    await async_get_stream_source(hass, entity_id)
    async_fire_time_changed(
        hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
    )
    await hass.async_block_till_done()
    stream.stop.assert_not_awaited()

    async_fire_time_changed(
        hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
    )
    await hass.async_block_till_done()
    stream.stop.assert_awaited_once()
    assert camera.stream is None

    second_stream = _idle_stream_mock()
    with patch(
        "homeassistant.components.camera.entity.create_stream",
        return_value=second_stream,
    ) as create_stream:
        assert await camera.async_create_stream() is second_stream
        assert create_stream.call_args.args[1] == second_url
        assert mock_imou_ha_device_manager.async_get_device_stream.await_count == 2


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_preload_stream_keeps_stream_without_outputs(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Preloaded streams stay cached when outputs are empty but the worker keeps running."""
    mock_imou_ha_device_manager.async_get_device_stream.return_value = TEST_STREAM_URL
    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    camera = get_camera_from_entity_id(hass, entity_id)
    stream = _idle_stream_mock(preload_stream=True)
    camera.stream = stream

    await async_get_stream_source(hass, entity_id)
    for _ in range(STREAM_IDLE_MAX_RESCHEDULES + 2):
        async_fire_time_changed(
            hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
        )
        await hass.async_block_till_done()

    stream.stop.assert_not_awaited()
    assert camera.stream is stream


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_stuck_stream_outputs_are_dropped_after_startup_timeout(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Outputs that never produce segments do not reschedule forever."""
    mock_imou_ha_device_manager.async_get_device_stream.return_value = TEST_STREAM_URL
    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    camera = get_camera_from_entity_id(hass, entity_id)
    stream = _idle_stream_mock()
    stream.outputs.return_value = {"hls": _stream_output_mock(has_segment=False)}
    camera.stream = stream

    await async_get_stream_source(hass, entity_id)
    for _ in range(STREAM_IDLE_MAX_RESCHEDULES):
        async_fire_time_changed(
            hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
        )
        await hass.async_block_till_done()
        stream.stop.assert_not_awaited()

    async_fire_time_changed(
        hass, dt_util.utcnow() + STREAM_IDLE_CHECK + timedelta(seconds=2)
    )
    await hass.async_block_till_done()
    stream.stop.assert_awaited_once()
    assert camera.stream is None


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_camera_image(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Still image fetch calls the vendor library with the configured wait time."""
    mock_imou_ha_device_manager.async_get_device_image.return_value = TEST_IMAGE_BYTES

    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    image = await async_get_image(hass, entity_id)

    assert image.content == TEST_IMAGE_BYTES
    mock_imou_ha_device_manager.async_get_device_image.assert_awaited_once()
    call = mock_imou_ha_device_manager.async_get_device_image.await_args
    assert call is not None
    assert call.args[1] == PYIMOUAPI_SNAPSHOT_WAIT_SECONDS


@pytest.mark.parametrize(
    "camera_key",
    ["camera_sd", "camera_hd"],
)
@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        pytest.param(
            [
                create_online_device(
                    "d1",
                    "Device 1",
                    channel_id="1",
                    button_keys=(),
                )
            ],
            id="no_detect_switches",
        ),
        pytest.param(
            [
                create_online_device(
                    "d1",
                    "Device 1",
                    channel_id="1",
                    button_keys=(),
                    switches={
                        PARAM_HEADER_DETECT: {PARAM_STATE: True},
                        PARAM_MOTION_DETECT: {PARAM_STATE: False},
                    },
                )
            ],
            id="header_detect_on",
        ),
        pytest.param(
            [
                create_online_device(
                    "d1",
                    "Device 1",
                    channel_id="1",
                    button_keys=(),
                    switches={
                        PARAM_HEADER_DETECT: {PARAM_STATE: False},
                        PARAM_MOTION_DETECT: {PARAM_STATE: True},
                    },
                )
            ],
            id="motion_detect_on",
        ),
        pytest.param(
            [
                create_online_device(
                    "d1",
                    "Device 1",
                    channel_id="1",
                    button_keys=(),
                    switches={
                        PARAM_HEADER_DETECT: {PARAM_STATE: True},
                        PARAM_MOTION_DETECT: {PARAM_STATE: True},
                    },
                )
            ],
            id="both_detect_on",
        ),
    ],
    indirect=True,
)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_camera_access_token",
    "init_integration",
)
async def test_camera_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    camera_key: str,
) -> None:
    """Snapshot full camera state for motion detection switch combinations."""
    entity_id = _camera_entity_id(
        entity_registry, mock_config_entry, camera_key=camera_key
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state == snapshot


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_camera_stream_source_propagates_api_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Imou API errors from stream fetch surface to the caller."""
    mock_imou_ha_device_manager.async_get_device_stream.side_effect = ImouException(
        "stream failure"
    )

    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    with pytest.raises(
        HomeAssistantError,
        match="Could not get the live stream URL from Imou",
    ):
        await async_get_stream_source(hass, entity_id)


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_camera_stream_source_invalid_auth_starts_reauth(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Rejected credentials while fetching a stream start reauthentication."""
    mock_imou_ha_device_manager.async_get_device_stream.side_effect = (
        InvalidAppIdOrSecretException("fail")
    )

    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    with pytest.raises(
        HomeAssistantError, match="Imou rejected the App ID and App secret"
    ):
        await async_get_stream_source(hass, entity_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert any(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_camera_image_propagates_api_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Imou API errors from snapshot fetch surface to the caller."""
    mock_imou_ha_device_manager.async_get_device_image.side_effect = ImouException(
        "image failure"
    )

    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    with pytest.raises(
        HomeAssistantError,
        match="Could not get a snapshot from Imou",
    ):
        await async_get_image(hass, entity_id)


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_camera_image_invalid_auth_starts_reauth(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Rejected credentials while fetching a snapshot start reauthentication."""
    mock_imou_ha_device_manager.async_get_device_image.side_effect = (
        InvalidAppIdOrSecretException("fail")
    )

    entity_id = _camera_entity_id(entity_registry, mock_config_entry)
    with pytest.raises(
        HomeAssistantError, match="Imou rejected the App ID and App secret"
    ):
        await async_get_image(hass, entity_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert any(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                channel_id="1",
                button_keys=(),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_camera_entities_removed_when_device_leaves_account(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Camera entities are removed when the device is no longer on the account."""
    camera_entries = [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.domain == "camera"
    ]
    assert {entry.unique_id for entry in camera_entries} == {
        "d1_1$camera_sd",
        "d1_1$camera_hd",
    }
    for camera_entry in camera_entries:
        assert hass.states.get(camera_entry.entity_id).state != STATE_UNAVAILABLE

    mock_imou_ha_device_manager.async_get_devices.return_value = []

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
        == []
    )
    for camera_entry in camera_entries:
        assert hass.states.get(camera_entry.entity_id) is None
