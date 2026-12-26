"""The tests for the camera component."""

import asyncio
from collections.abc import Callable
from enum import StrEnum
import errno
from http import HTTPStatus
import io
from types import ModuleType
from typing import Any
from unittest.mock import ANY, AsyncMock, Mock, PropertyMock, mock_open, patch

from aiohttp import hdrs
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    import_and_test_deprecated_constant,
    import_and_test_deprecated_constant_enum,
    setup_test_component_platform,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components import camera
from homeassistant.components.camera import (
    Camera,
    CameraService,
    CameraServiceArgument,
    async_register_webrtc_provider,
)
from homeassistant.components.camera.const import (
    DOMAIN,
    PREF_ORIENTATION,
    PREF_PRELOAD_STREAM,
    PREVIEW_FEATURE_TWO_WAY_AUDIO,
    StreamType,
)
from homeassistant.components.camera.helper import get_camera_from_entity_id
from homeassistant.components.camera.prefs import get_dynamic_camera_stream_settings
from homeassistant.components.labs import async_update_preview_feature
from homeassistant.components.websocket_api import TYPE_RESULT
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .common import EMPTY_8_6_JPEG, STREAM_SOURCE, SomeTestProvider, mock_turbo_jpeg


@pytest.fixture(name="image_mock_url")
async def image_mock_url_fixture(hass: HomeAssistant) -> None:
    """Fixture for get_image tests."""
    await async_setup_component(
        hass, camera.DOMAIN, {camera.DOMAIN: {"platform": "demo"}}
    )
    await hass.async_block_till_done()


@pytest.fixture
async def register_provider_and_get_camera(
    hass: HomeAssistant,
) -> tuple[Camera, Callable[[], None]]:
    """Fixture for mock camera."""
    await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    # Register test provider
    unsub = await _register_test_webrtc_provider(hass)
    camera_obj = get_camera_from_entity_id(hass, "camera.demo_camera")
    assert camera_obj.webrtc_provider is not None
    return camera_obj, unsub


@pytest.mark.usefixtures("image_mock_url")
async def test_get_image_from_camera(hass: HomeAssistant) -> None:
    """Grab an image from camera entity."""

    with patch(
        "homeassistant.components.demo.camera.Path.read_bytes",
        autospec=True,
        return_value=b"Test",
    ) as mock_camera:
        image = await camera.async_get_image(hass, "camera.demo_camera")

    assert mock_camera.called
    assert image.content == b"Test"


@pytest.mark.usefixtures("image_mock_url")
async def test_get_image_from_camera_with_width_height(hass: HomeAssistant) -> None:
    """Grab an image from camera entity with width and height."""

    turbo_jpeg = mock_turbo_jpeg(
        first_width=16, first_height=12, second_width=300, second_height=200
    )
    with (
        patch(
            "homeassistant.components.camera.img_util.TurboJPEGSingleton.instance",
            return_value=turbo_jpeg,
        ),
        patch(
            "homeassistant.components.demo.camera.Path.read_bytes",
            autospec=True,
            return_value=b"Test",
        ) as mock_camera,
    ):
        image = await camera.async_get_image(
            hass, "camera.demo_camera", width=640, height=480
        )

    assert mock_camera.called
    assert image.content == b"Test"


@pytest.mark.usefixtures("image_mock_url")
async def test_get_image_from_camera_with_width_height_scaled(
    hass: HomeAssistant,
) -> None:
    """Grab an image from camera entity with width and height and scale it."""

    turbo_jpeg = mock_turbo_jpeg(
        first_width=16, first_height=12, second_width=300, second_height=200
    )
    with (
        patch(
            "homeassistant.components.camera.img_util.TurboJPEGSingleton.instance",
            return_value=turbo_jpeg,
        ),
        patch(
            "homeassistant.components.demo.camera.Path.read_bytes",
            autospec=True,
            return_value=b"Valid jpeg",
        ) as mock_camera,
    ):
        image = await camera.async_get_image(
            hass, "camera.demo_camera", width=4, height=3
        )

    assert mock_camera.called
    assert image.content_type == "image/jpg"
    assert image.content == EMPTY_8_6_JPEG


@pytest.mark.usefixtures("image_mock_url")
async def test_get_image_from_camera_not_jpeg(hass: HomeAssistant) -> None:
    """Grab an image from camera entity that we cannot scale."""

    turbo_jpeg = mock_turbo_jpeg(
        first_width=16, first_height=12, second_width=300, second_height=200
    )
    with (
        patch(
            "homeassistant.components.camera.img_util.TurboJPEGSingleton.instance",
            return_value=turbo_jpeg,
        ),
        patch(
            "homeassistant.components.demo.camera.Path.read_bytes",
            autospec=True,
            return_value=b"png",
        ) as mock_camera,
    ):
        image = await camera.async_get_image(
            hass, "camera.demo_camera_png", width=4, height=3
        )

    assert mock_camera.called
    assert image.content_type == "image/png"
    assert image.content == b"png"


@pytest.mark.usefixtures("mock_camera")
async def test_get_stream_source_from_camera(
    hass: HomeAssistant, mock_stream_source: AsyncMock
) -> None:
    """Fetch stream source from camera entity."""

    stream_source = await camera.async_get_stream_source(hass, "camera.demo_camera")

    assert mock_stream_source.called
    assert stream_source == STREAM_SOURCE


@pytest.mark.usefixtures("image_mock_url")
async def test_get_image_without_exists_camera(hass: HomeAssistant) -> None:
    """Try to get image without exists camera."""
    with (
        patch(
            "homeassistant.helpers.entity_component.EntityComponent.get_entity",
            return_value=None,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await camera.async_get_image(hass, "camera.demo_camera")
    assert exc_info.value.translation_key == "camera_not_found"


@pytest.mark.usefixtures("image_mock_url")
async def test_get_image_cancelled(hass: HomeAssistant) -> None:
    """Test cancelling fetching an image propagates the cancellation."""
    started = asyncio.Event()

    async def _camera_image(*args: Any, **kwargs: Any) -> bytes:
        started.set()
        await asyncio.Event().wait()
        return b"Test"

    with patch(
        "homeassistant.components.demo.camera.DemoCamera.async_camera_image",
        side_effect=_camera_image,
    ):
        task = hass.async_create_task(
            camera.async_get_image(hass, "camera.demo_camera")
        )
        await started.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.usefixtures("image_mock_url")
async def test_get_image_with_timeout(hass: HomeAssistant) -> None:
    """Try to get image with timeout."""
    with (
        patch(
            "homeassistant.components.demo.camera.DemoCamera.async_camera_image",
            side_effect=TimeoutError,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await camera.async_get_image(hass, "camera.demo_camera")
    assert exc_info.value.translation_key == "image_unavailable"


@pytest.mark.usefixtures("image_mock_url")
async def test_get_image_fails(hass: HomeAssistant) -> None:
    """Try to get image with timeout."""
    with (
        patch(
            "homeassistant.components.demo.camera.DemoCamera.async_camera_image",
            return_value=None,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await camera.async_get_image(hass, "camera.demo_camera")
    assert exc_info.value.translation_key == "image_unavailable"


@pytest.mark.usefixtures("mock_camera")
async def test_snapshot_service(hass: HomeAssistant) -> None:
    """Test snapshot service."""
    mopen = mock_open()

    with (
        patch("homeassistant.components.camera.services.open", mopen, create=True),
        patch(
            "homeassistant.components.camera.services.os.makedirs",
        ),
        patch.object(hass.config, "is_allowed_path", return_value=True),
    ):
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.SNAPSHOT,
            {
                TargetKey.ENTITY_ID: "camera.demo_camera",
                CameraServiceArgument.FILENAME: "/test/snapshot.jpg",
            },
            blocking=True,
        )

        mopen.assert_called_once_with("/test/snapshot.jpg", "wb")

        mock_write = mopen().write

        assert len(mock_write.mock_calls) == 1
        assert mock_write.mock_calls[0][1][0] == b"Test"


@pytest.mark.usefixtures("mock_camera")
async def test_snapshot_service_entity_id_variable_removed(hass: HomeAssistant) -> None:
    """Test filename no longer receives a pre-defined entity_id variable."""
    mopen = mock_open()

    with (
        patch("homeassistant.components.camera.services.open", mopen, create=True),
        patch(
            "homeassistant.components.camera.services.os.makedirs",
        ),
        patch.object(hass.config, "is_allowed_path", return_value=True),
    ):
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.SNAPSHOT,
            {
                TargetKey.ENTITY_ID: "camera.demo_camera",
                CameraServiceArgument.FILENAME: "/test/snapshot_{{ entity_id }}.jpg",
            },
            blocking=True,
        )

        mopen.assert_called_once_with("/test/snapshot_.jpg", "wb")


@pytest.mark.usefixtures("mock_camera")
async def test_snapshot_service_not_allowed_path(hass: HomeAssistant) -> None:
    """Test snapshot service with a not allowed path."""
    mopen = mock_open()

    with (
        patch("homeassistant.components.camera.services.open", mopen, create=True),
        patch(
            "homeassistant.components.camera.services.os.makedirs",
        ),
        pytest.raises(
            ServiceValidationError,
            match="Cannot write to /test/snapshot.jpg because access to this path is not allowed",
        ),
    ):
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.SNAPSHOT,
            {
                TargetKey.ENTITY_ID: "camera.demo_camera",
                CameraServiceArgument.FILENAME: "/test/snapshot.jpg",
            },
            blocking=True,
        )


@pytest.mark.usefixtures("mock_camera")
@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        pytest.param(
            errno.EACCES, "os_write_permission_denied", id="permission_denied"
        ),
        pytest.param(errno.ENOSPC, "os_write_no_space", id="no_space"),
        pytest.param(errno.EROFS, "os_write_read_only", id="read_only"),
        pytest.param(errno.ENOENT, "os_write_dir_not_found", id="dir_not_found"),
        pytest.param(errno.EIO, "os_write_error", id="other"),
    ],
)
async def test_snapshot_service_write_error(
    hass: HomeAssistant, error: int, translation_key: str
) -> None:
    """Test snapshot service when the image can't be written."""
    with (
        patch.object(hass.config, "is_allowed_path", return_value=True),
        patch(
            "homeassistant.components.camera.services.os.makedirs",
            side_effect=OSError(error, "Error"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.SNAPSHOT,
            {
                TargetKey.ENTITY_ID: "camera.demo_camera",
                CameraServiceArgument.FILENAME: "/test/snapshot.jpg",
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == HOMEASSISTANT_DOMAIN
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"path": "/test/snapshot.jpg"}


@pytest.mark.usefixtures("mock_camera")
async def test_snapshot_service_timeout(hass: HomeAssistant) -> None:
    """Test snapshot service when getting the image times out."""
    with (
        patch.object(hass.config, "is_allowed_path", return_value=True),
        patch(
            "homeassistant.components.demo.camera.DemoCamera.async_camera_image",
            side_effect=TimeoutError,
        ),
        pytest.raises(
            HomeAssistantError,
            match="Unable to get snapshot: timed out after 10 seconds",
        ),
    ):
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.SNAPSHOT,
            {
                TargetKey.ENTITY_ID: "camera.demo_camera",
                CameraServiceArgument.FILENAME: "/test/snapshot.jpg",
            },
            blocking=True,
        )


@pytest.mark.usefixtures("mock_camera", "mock_stream")
async def test_websocket_stream_no_source(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test camera/stream websocket command with camera with no source."""
    await async_setup_component(hass, DOMAIN, {})

    # Request playlist through WebSocket
    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 6, "type": "camera/stream", "entity_id": "camera.demo_camera"}
    )
    msg = await client.receive_json()

    # Assert WebSocket response
    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]


@pytest.mark.usefixtures("mock_camera", "mock_stream")
async def test_websocket_camera_stream(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, mock_create_stream: Mock
) -> None:
    """Test camera/stream websocket command."""
    await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.components.demo.camera.DemoCamera.stream_source",
        return_value="http://example.com",
    ):
        # Request playlist through WebSocket
        client = await hass_ws_client(hass)
        await client.send_json(
            {"id": 6, "type": "camera/stream", "entity_id": "camera.demo_camera"}
        )
        msg = await client.receive_json()

        # Assert WebSocket response
        assert mock_create_stream.endpoint_url.called
        assert msg["id"] == 6
        assert msg["type"] == TYPE_RESULT
        assert msg["success"]
        assert msg["result"]["url"][-13:] == "playlist.m3u8"


@pytest.mark.usefixtures("mock_camera")
async def test_websocket_get_prefs(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get camera preferences websocket command."""
    await async_setup_component(hass, DOMAIN, {})

    # Request preferences through websocket
    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 7, "type": "camera/get_prefs", "entity_id": "camera.demo_camera"}
    )
    msg = await client.receive_json()

    # Assert WebSocket response
    assert msg["success"]


@pytest.mark.usefixtures("mock_camera")
async def test_websocket_update_prefs_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test updating camera preferences requires admin."""
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json(
        {
            "id": 7,
            "type": "camera/update_prefs",
            "entity_id": "camera.demo_camera",
            "preload_stream": True,
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


@pytest.mark.usefixtures("mock_camera")
async def test_websocket_update_preload_prefs(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test updating camera preferences."""

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 7, "type": "camera/get_prefs", "entity_id": "camera.demo_camera"}
    )
    msg = await client.receive_json()

    # The default prefs should be returned. Preload stream should be False
    assert msg["success"]
    assert msg["result"][PREF_PRELOAD_STREAM] is False

    # Update the preference
    await client.send_json(
        {
            "id": 8,
            "type": "camera/update_prefs",
            "entity_id": "camera.demo_camera",
            "preload_stream": True,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"][PREF_PRELOAD_STREAM] is True

    # Check that the preference was saved
    await client.send_json(
        {"id": 9, "type": "camera/get_prefs", "entity_id": "camera.demo_camera"}
    )
    msg = await client.receive_json()
    # preload_stream entry for this camera should have been added
    assert msg["result"][PREF_PRELOAD_STREAM] is True


@pytest.mark.usefixtures("mock_camera")
async def test_websocket_update_orientation_prefs(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test updating camera preferences."""
    await async_setup_component(hass, "homeassistant", {})

    client = await hass_ws_client(hass)

    # Try sending orientation update for entity not in entity registry
    await client.send_json(
        {
            "id": 10,
            "type": "camera/update_prefs",
            "entity_id": "camera.demo_uniquecamera",
            "orientation": 3,
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "update_failed"

    assert not entity_registry.async_get("camera.demo_uniquecamera")
    # Since we don't have a unique id, we need to create a registry entry
    entity_registry.async_get_or_create(DOMAIN, "demo", "uniquecamera")
    entity_registry.async_update_entity_options(
        "camera.demo_uniquecamera",
        DOMAIN,
        {},
    )

    await client.send_json(
        {
            "id": 11,
            "type": "camera/update_prefs",
            "entity_id": "camera.demo_uniquecamera",
            "orientation": 3,
        }
    )
    response = await client.receive_json()
    assert response["success"]

    er_camera_prefs = entity_registry.async_get("camera.demo_uniquecamera").options[
        DOMAIN
    ]
    assert er_camera_prefs[PREF_ORIENTATION] == camera.Orientation.ROTATE_180
    assert response["result"][PREF_ORIENTATION] == er_camera_prefs[PREF_ORIENTATION]
    # Check that the preference was saved
    await client.send_json(
        {"id": 12, "type": "camera/get_prefs", "entity_id": "camera.demo_uniquecamera"}
    )
    msg = await client.receive_json()
    # orientation entry for this camera should have been added
    assert msg["result"]["orientation"] == camera.Orientation.ROTATE_180


@pytest.mark.usefixtures("mock_camera_with_device", "mock_camera")
async def test_prefs_follow_entity_id_change(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test camera preferences move with the camera when its entity_id changes."""
    old_entity_id = entity_registry.async_get_entity_id(DOMAIN, "demo", "Demo camera")
    assert old_entity_id
    new_entity_id = "camera.renamed"
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "camera/update_prefs",
            "entity_id": old_entity_id,
            "preload_stream": True,
            "orientation": camera.Orientation.ROTATE_180,
        }
    )
    assert (await client.receive_json())["success"]
    # The same object is handed to the camera's Stream
    stream_settings = await get_dynamic_camera_stream_settings(hass, old_entity_id)

    entity_registry.async_update_entity(old_entity_id, new_entity_id=new_entity_id)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(new_entity_id)

    await client.send_json_auto_id(
        {"type": "camera/get_prefs", "entity_id": new_entity_id}
    )
    msg = await client.receive_json()
    assert msg["result"] == {
        PREF_PRELOAD_STREAM: True,
        PREF_ORIENTATION: camera.Orientation.ROTATE_180,
    }
    assert hass_storage[DOMAIN]["data"] == {new_entity_id: {PREF_PRELOAD_STREAM: True}}

    await client.send_json_auto_id(
        {
            "type": "camera/update_prefs",
            "entity_id": new_entity_id,
            "preload_stream": False,
            "orientation": camera.Orientation.ROTATE_LEFT,
        }
    )
    assert (await client.receive_json())["success"]
    # Updates through the new entity_id reach the running stream
    assert stream_settings == camera.DynamicStreamSettings(
        preload_stream=False, orientation=camera.Orientation.ROTATE_LEFT
    )
    assert (
        await get_dynamic_camera_stream_settings(hass, new_entity_id) is stream_settings
    )


@pytest.mark.usefixtures("mock_camera", "mock_stream")
async def test_play_stream_service_no_source(hass: HomeAssistant) -> None:
    """Test camera play_stream service."""
    data = {
        TargetKey.ENTITY_ID: "camera.demo_camera",
        CameraServiceArgument.MEDIA_PLAYER: "media_player.test",
    }
    with pytest.raises(HomeAssistantError):
        # Call service
        await hass.services.async_call(
            camera.DOMAIN, CameraService.PLAY_STREAM, data, blocking=True
        )


@pytest.mark.usefixtures("mock_camera", "mock_stream")
async def test_handle_play_stream_service(
    hass: HomeAssistant, mock_create_stream: Mock
) -> None:
    """Test camera play_stream service."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    await async_setup_component(hass, "media_player", {})
    with patch(
        "homeassistant.components.demo.camera.DemoCamera.stream_source",
        return_value="http://example.com",
    ):
        # Call service
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.PLAY_STREAM,
            {
                TargetKey.ENTITY_ID: "camera.demo_camera",
                CameraServiceArgument.MEDIA_PLAYER: "media_player.test",
            },
            blocking=True,
        )
        # So long as we request the stream, the rest should be covered
        # by the play_media service tests.
        assert mock_create_stream.endpoint_url.called


@pytest.mark.usefixtures("mock_stream")
async def test_no_preload_stream(hass: HomeAssistant, mock_create_stream: Mock) -> None:
    """Test camera preload preference."""
    demo_settings = camera.DynamicStreamSettings()
    with (
        patch(
            "homeassistant.components.camera.prefs.CameraPreferences.get_dynamic_stream_settings",
            return_value=demo_settings,
        ),
        patch(
            "homeassistant.components.demo.camera.DemoCamera.stream_source",
            new_callable=PropertyMock,
        ) as mock_stream_source,
    ):
        mock_stream_source.return_value = io.BytesIO()
        await async_setup_component(hass, DOMAIN, {DOMAIN: {"platform": "demo"}})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        assert not mock_create_stream.endpoint_url.called


@pytest.mark.usefixtures("mock_stream")
async def test_preload_stream(hass: HomeAssistant, mock_create_stream: Mock) -> None:
    """Test camera preload preference."""
    demo_settings = camera.DynamicStreamSettings(preload_stream=True)
    with (
        patch(
            "homeassistant.components.camera.prefs.CameraPreferences.get_dynamic_stream_settings",
            return_value=demo_settings,
        ),
        patch(
            "homeassistant.components.demo.camera.DemoCamera.stream_source",
            return_value="http://example.com",
        ),
    ):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"platform": "demo"}})
        await hass.async_block_till_done()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        assert mock_create_stream.start.called


@pytest.mark.usefixtures("mock_camera")
async def test_record_service_not_supported(hass: HomeAssistant) -> None:
    """Test record service on a camera without stream support."""
    with pytest.raises(
        ServiceValidationError,
        match="Camera camera.demo_camera does not support recording",
    ):
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.RECORD,
            {
                TargetKey.ENTITY_ID: "camera.demo_camera",
                CameraServiceArgument.FILENAME: "/test/recording.mp4",
            },
            blocking=True,
        )


@pytest.mark.usefixtures("mock_camera", "mock_stream")
async def test_record_service(hass: HomeAssistant) -> None:
    """Test record service."""
    with (
        patch(
            "homeassistant.components.demo.camera.DemoCamera.stream_source",
            return_value="http://example.com",
        ),
        patch(
            "homeassistant.components.stream.Stream.async_record",
            autospec=True,
        ) as mock_record,
    ):
        # Call service
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.RECORD,
            {
                TargetKey.ENTITY_ID: "camera.demo_camera",
                CameraServiceArgument.FILENAME: "/test/recording.mpg",
            },
            blocking=True,
        )
        # So long as we call stream.record, the rest should be covered
        # by those tests.
        mock_record.assert_called_once_with(
            ANY, "/test/recording.mpg", duration=30, lookback=0
        )


@pytest.mark.usefixtures("mock_camera")
async def test_camera_proxy_stream(hass_client: ClientSessionGenerator) -> None:
    """Test record service."""

    client = await hass_client()

    async with client.get("/api/camera_proxy_stream/camera.demo_camera") as response:
        assert response.status == HTTPStatus.OK

    with patch(
        "homeassistant.components.demo.camera.DemoCamera.handle_async_mjpeg_stream",
        return_value=None,
    ):
        async with await client.get(
            "/api/camera_proxy_stream/camera.demo_camera"
        ) as response:
            assert response.status == HTTPStatus.BAD_GATEWAY


@pytest.mark.usefixtures("mock_camera")
async def test_camera_proxy_unauthenticated(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test camera_proxy with an unauthenticated client."""
    client = await hass_client_no_auth()

    # Invalid token and no Authorization header: skip ban by 403
    resp = await client.get("/api/camera_proxy/camera.demo_camera?token=invalid_token")
    assert resp.status == HTTPStatus.FORBIDDEN

    # An invalid Bearer token is a real auth attempt, return 401 so the ban
    # middleware can handle it.
    resp = await client.get(
        "/api/camera_proxy/camera.demo_camera",
        headers={hdrs.AUTHORIZATION: "blabla"},
    )
    assert resp.status == HTTPStatus.UNAUTHORIZED

    # A valid access token in the query is accepted.
    state = hass.states.get("camera.demo_camera")
    resp = await client.get(state.attributes["entity_picture"])
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"Test"

    # Unknown entity while unauthenticated returns 401
    resp = await client.get("/api/camera_proxy/camera.unknown")
    assert resp.status == HTTPStatus.UNAUTHORIZED


@pytest.mark.usefixtures("mock_camera")
async def test_camera_proxy_authenticated_unknown_entity(
    hass_client: ClientSessionGenerator,
) -> None:
    """Test camera_proxy for an unknown entity with an authenticated client."""
    client = await hass_client()

    resp = await client.get("/api/camera_proxy/camera.unknown")
    assert resp.status == HTTPStatus.NOT_FOUND


@pytest.mark.usefixtures("mock_camera")
async def test_state_streaming(hass: HomeAssistant) -> None:
    """Camera state."""
    demo_camera = hass.states.get("camera.demo_camera")
    assert demo_camera is not None
    assert demo_camera.state == camera.CameraState.STREAMING


@pytest.mark.usefixtures("mock_camera", "mock_stream", "mock_create_stream")
async def test_stream_unavailable(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, mock_create_stream: Mock
) -> None:
    """Camera state."""
    await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.components.demo.camera.DemoCamera.stream_source",
        return_value="http://example.com",
    ):
        # Request playlist through WebSocket. We just want to create the stream
        # but don't care about the result.
        client = await hass_ws_client(hass)
        await client.send_json(
            {"id": 10, "type": "camera/stream", "entity_id": "camera.demo_camera"}
        )
        await client.receive_json()
        assert mock_create_stream.set_update_callback.called

    # Simulate the stream going unavailable
    callback = mock_create_stream.set_update_callback.call_args.args[0]
    mock_create_stream.available = False
    callback()
    await hass.async_block_till_done()

    demo_camera = hass.states.get("camera.demo_camera")
    assert demo_camera is not None
    assert demo_camera.state == STATE_UNAVAILABLE

    # Simulate stream becomes available
    mock_create_stream.available = True
    callback()
    await hass.async_block_till_done()

    demo_camera = hass.states.get("camera.demo_camera")
    assert demo_camera is not None
    assert demo_camera.state == camera.CameraState.STREAMING


@pytest.mark.usefixtures("mock_camera")
async def test_use_stream_for_stills(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test that the component can grab images from stream."""

    client = await hass_client()

    with (
        patch(
            "homeassistant.components.demo.camera.DemoCamera.stream_source",
            return_value=None,
        ) as mock_stream_source,
        patch(
            "homeassistant.components.demo.camera.DemoCamera.use_stream_for_stills",
            return_value=True,
        ),
    ):
        # First test when the integration does not support stream should fail
        resp = await client.get("/api/camera_proxy/camera.demo_camera_without_stream")
        await hass.async_block_till_done()
        mock_stream_source.assert_not_called()
        assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
        # Test when the integration does not provide a stream_source should fail
        resp = await client.get("/api/camera_proxy/camera.demo_camera")
        await hass.async_block_till_done()
        mock_stream_source.assert_called_once()
        assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR

    with (
        patch(
            "homeassistant.components.demo.camera.DemoCamera.stream_source",
            return_value="rtsp://some_source",
        ) as mock_stream_source,
        patch(
            "homeassistant.components.camera.entity.create_stream"
        ) as mock_create_stream,
        patch(
            "homeassistant.components.demo.camera.DemoCamera.use_stream_for_stills",
            return_value=True,
        ),
    ):
        # Now test when creating the stream succeeds
        mock_stream = Mock()
        mock_stream.async_get_image = AsyncMock()
        mock_stream.async_get_image.return_value = b"stream_keyframe_image"
        mock_create_stream.return_value = mock_stream

        # should start the stream and get the image
        resp = await client.get("/api/camera_proxy/camera.demo_camera")
        await hass.async_block_till_done()
        mock_create_stream.assert_called_once()
        mock_stream.async_get_image.assert_called_once()
        assert resp.status == HTTPStatus.OK
        assert await resp.read() == b"stream_keyframe_image"


@pytest.mark.usefixtures("mock_camera")
async def test_entity_picture_url_changes_on_token_update(hass: HomeAssistant) -> None:
    """Test the token is rotated and entity entity picture cache is cleared."""
    await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    camera_state = hass.states.get("camera.demo_camera")
    original_picture = camera_state.attributes["entity_picture"]
    assert "token=" in original_picture

    async_fire_time_changed(hass, dt_util.utcnow() + camera.TOKEN_CHANGE_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    camera_state = hass.states.get("camera.demo_camera")
    new_entity_picture = camera_state.attributes["entity_picture"]
    assert new_entity_picture != original_picture
    assert "token=" in new_entity_picture


class _RenameCamera(Camera):
    """Camera running no add or remove code of its own, renamed in place."""

    _attr_name = "Rename me"
    _attr_supported_features = camera.CameraEntityFeature.STREAM
    _attr_unique_id = "rename_me"

    async def stream_source(self) -> str | None:
        """Return the stream source."""
        return STREAM_SOURCE

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes:
        """Return an image."""
        return b"Test"


class _ReAddedRenameCamera(_RenameCamera):
    """Camera extending async_added_to_hass, removed and re-added on rename."""

    async def async_added_to_hass(self) -> None:
        """Run when the entity has been added to hass."""


@pytest.mark.parametrize(
    ("camera_class", "re_added"),
    [
        pytest.param(_RenameCamera, False, id="in_place"),
        pytest.param(_ReAddedRenameCamera, True, id="remove_and_add"),
    ],
)
async def test_entity_picture_url_changes_on_entity_id_change(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    camera_class: type[_RenameCamera],
    re_added: bool,
) -> None:
    """Test the entity picture, proxy and WebRTC provider follow an entity_id change."""
    camera_obj = camera_class()
    setup_test_component_platform(hass, DOMAIN, [camera_obj])
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"platform": "test"}})
    await hass.async_block_till_done()
    provider = SomeTestProvider()
    async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    assert camera_obj.webrtc_provider is provider

    old_picture = hass.states.get("camera.rename_me").attributes["entity_picture"]
    assert old_picture.startswith("/api/camera_proxy/camera.rename_me?token=")

    with (
        patch.object(provider, "async_register_camera", AsyncMock()) as mock_register,
        patch.object(
            provider, "async_unregister_camera", AsyncMock()
        ) as mock_unregister,
    ):
        entity_registry.async_update_entity(
            "camera.rename_me", new_entity_id="camera.renamed"
        )
        await hass.async_block_till_done()

    assert hass.states.get("camera.rename_me") is None
    new_picture = hass.states.get("camera.renamed").attributes["entity_picture"]
    # The token is unchanged, only the entity_id in the URL follows the rename
    assert new_picture == old_picture.replace("camera.rename_me", "camera.renamed")
    # The WebRTC provider is only registered again when re-added
    assert camera_obj.webrtc_provider is provider
    assert mock_register.call_count == int(re_added)
    assert mock_unregister.call_count == int(re_added)

    client = await hass_client()
    resp = await client.get(new_picture)
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"Test"
    resp = await client.get(old_picture)
    assert resp.status == HTTPStatus.NOT_FOUND


async def _register_test_webrtc_provider(hass: HomeAssistant) -> Callable[[], None]:
    provider = SomeTestProvider()
    unsub = async_register_webrtc_provider(hass, provider)
    await hass.async_block_till_done()
    return unsub


async def _test_capabilities(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    expected_stream_types: set[StreamType],
    expected_stream_types_with_webrtc_provider: set[StreamType],
    expected_two_way_audio: bool = False,
    expected_two_way_audio_with_webrtc_provider: bool = False,
) -> None:
    """Test camera capabilities."""
    await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    async def test(expected_types: set[StreamType], two_way_audio: bool) -> None:
        camera_obj = get_camera_from_entity_id(hass, entity_id)
        capabilities = camera_obj.camera_capabilities
        assert capabilities == camera.CameraCapabilities(
            expected_types, two_way_audio=two_way_audio
        )

        # Request capabilities through WebSocket
        client = await hass_ws_client(hass)
        await client.send_json_auto_id(
            {"type": "camera/capabilities", "entity_id": entity_id}
        )
        msg = await client.receive_json()

        # Assert WebSocket response
        assert msg["type"] == TYPE_RESULT
        assert msg["success"]
        assert msg["result"] == {
            "frontend_stream_types": ANY,
            "two_way_audio": two_way_audio,
        }
        assert sorted(msg["result"]["frontend_stream_types"]) == sorted(expected_types)

    await test(expected_stream_types, expected_two_way_audio)

    # Test with WebRTC provider
    await _register_test_webrtc_provider(hass)
    await test(
        expected_stream_types_with_webrtc_provider,
        expected_two_way_audio_with_webrtc_provider,
    )


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_camera_capabilities_hls(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test HLS camera capabilities."""
    await _test_capabilities(
        hass,
        hass_ws_client,
        "camera.demo_camera",
        {StreamType.HLS},
        {StreamType.HLS, StreamType.WEB_RTC},
    )


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_camera_capabilities_webrtc(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test WebRTC camera capabilities."""

    await _test_capabilities(
        hass, hass_ws_client, "camera.async", {StreamType.WEB_RTC}, {StreamType.WEB_RTC}
    )


async def _async_set_two_way_audio_preview_feature(
    hass: HomeAssistant, enabled: bool
) -> None:
    """Set up labs and set the two way audio preview feature."""
    assert await async_setup_component(hass, "labs", {})
    await async_update_preview_feature(
        hass, DOMAIN, PREVIEW_FEATURE_TWO_WAY_AUDIO, enabled
    )


@pytest.mark.parametrize(
    ("preview_feature_enabled", "expected_two_way_audio_with_webrtc_provider"),
    [
        pytest.param(True, True, id="preview_feature_enabled"),
        pytest.param(False, False, id="preview_feature_disabled"),
    ],
)
@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_camera_capabilities_two_way_audio_hls(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    preview_feature_enabled: bool,
    expected_two_way_audio_with_webrtc_provider: bool,
) -> None:
    """Test two way audio for HLS cameras needs a WebRTC provider and labs."""
    await _async_set_two_way_audio_preview_feature(hass, preview_feature_enabled)
    cam = get_camera_from_entity_id(hass, "camera.demo_camera")
    cam._attr_camera_entity_capabilities = camera.CameraEntityCapabilities(
        two_way_audio=True
    )

    await _test_capabilities(
        hass,
        hass_ws_client,
        cam.entity_id,
        {StreamType.HLS},
        {StreamType.HLS, StreamType.WEB_RTC},
        expected_two_way_audio_with_webrtc_provider=expected_two_way_audio_with_webrtc_provider,
    )


@pytest.mark.parametrize(
    ("preview_feature_enabled", "expected_two_way_audio"),
    [
        pytest.param(True, True, id="preview_feature_enabled"),
        pytest.param(False, False, id="preview_feature_disabled"),
    ],
)
@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_camera_capabilities_two_way_audio_native_webrtc(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    preview_feature_enabled: bool,
    expected_two_way_audio: bool,
) -> None:
    """Test two way audio for native WebRTC cameras needs the labs feature."""
    await _async_set_two_way_audio_preview_feature(hass, preview_feature_enabled)
    cam = get_camera_from_entity_id(hass, "camera.async")
    cam._attr_camera_entity_capabilities = camera.CameraEntityCapabilities(
        two_way_audio=True
    )

    await _test_capabilities(
        hass,
        hass_ws_client,
        cam.entity_id,
        {StreamType.WEB_RTC},
        {StreamType.WEB_RTC},
        expected_two_way_audio=expected_two_way_audio,
        expected_two_way_audio_with_webrtc_provider=expected_two_way_audio,
    )


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_camera_capabilities_two_way_audio_preview_feature_toggled(
    hass: HomeAssistant,
) -> None:
    """Test toggling the labs feature is reflected without reloading."""
    await _async_set_two_way_audio_preview_feature(hass, True)
    cam = get_camera_from_entity_id(hass, "camera.async")
    cam._attr_camera_entity_capabilities = camera.CameraEntityCapabilities(
        two_way_audio=True
    )
    assert cam.camera_capabilities.two_way_audio

    await async_update_preview_feature(
        hass, DOMAIN, PREVIEW_FEATURE_TWO_WAY_AUDIO, False
    )
    assert not cam.camera_capabilities.two_way_audio


@pytest.mark.usefixtures("mock_test_webrtc_cameras", "register_test_provider")
async def test_webrtc_provider_not_added_for_native_webrtc(
    hass: HomeAssistant,
) -> None:
    """Test that a WebRTC provider is not added for native WebRTC."""
    camera_obj = get_camera_from_entity_id(hass, "camera.async")
    assert camera_obj
    assert camera_obj.webrtc_provider is None
    assert camera_obj._supports_native_async_webrtc is True


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_camera_capabilities_changing_non_native_support(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test WebRTC camera capabilities."""
    cam = get_camera_from_entity_id(hass, "camera.demo_camera")
    assert (
        cam.supported_features
        == camera.CameraEntityFeature.ON_OFF | camera.CameraEntityFeature.STREAM
    )

    await _test_capabilities(
        hass,
        hass_ws_client,
        cam.entity_id,
        {StreamType.HLS},
        {StreamType.HLS, StreamType.WEB_RTC},
    )

    cam._attr_supported_features = camera.CameraEntityFeature(0)
    cam.async_write_ha_state()
    await hass.async_block_till_done()

    await _test_capabilities(hass, hass_ws_client, cam.entity_id, set(), set())


@pytest.mark.usefixtures("mock_test_webrtc_cameras")
async def test_camera_capabilities_changing_native_support(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test WebRTC camera capabilities."""
    cam = get_camera_from_entity_id(hass, "camera.async")
    assert cam.supported_features == camera.CameraEntityFeature.STREAM

    await _test_capabilities(
        hass, hass_ws_client, cam.entity_id, {StreamType.WEB_RTC}, {StreamType.WEB_RTC}
    )

    cam._attr_supported_features = camera.CameraEntityFeature(0)
    cam.async_write_ha_state()
    await hass.async_block_till_done()

    await _test_capabilities(hass, hass_ws_client, cam.entity_id, set(), set())


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_snapshot_service_webrtc_provider(
    hass: HomeAssistant,
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
) -> None:
    """Test snapshot service with the webrtc provider."""
    camera_obj, unsub = register_provider_and_get_camera

    with (
        patch.object(camera_obj, "use_stream_for_stills", return_value=True),
        patch("homeassistant.components.camera.services.open"),
        patch.object(
            camera_obj.webrtc_provider,
            "async_get_image",
            wraps=camera_obj.webrtc_provider.async_get_image,
        ) as webrtc_get_image_mock,
        patch.object(camera_obj, "stream", AsyncMock()) as stream_mock,
        patch(
            "homeassistant.components.camera.services.os.makedirs",
        ),
        patch.object(hass.config, "is_allowed_path", return_value=True),
    ):
        # WebRTC is not supporting get_image and the default implementation returns None
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.SNAPSHOT,
            {
                TargetKey.ENTITY_ID: camera_obj.entity_id,
                CameraServiceArgument.FILENAME: "/test/snapshot.jpg",
            },
            blocking=True,
        )
        stream_mock.async_get_image.assert_called_once()
        webrtc_get_image_mock.assert_called_once_with(
            camera_obj, width=None, height=None
        )

        webrtc_get_image_mock.reset_mock()
        stream_mock.reset_mock()

        # Now provider supports get_image
        webrtc_get_image_mock.return_value = b"Images bytes"
        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.SNAPSHOT,
            {
                TargetKey.ENTITY_ID: camera_obj.entity_id,
                CameraServiceArgument.FILENAME: "/test/snapshot.jpg",
            },
            blocking=True,
        )
        stream_mock.async_get_image.assert_not_called()
        webrtc_get_image_mock.assert_called_once_with(
            camera_obj, width=None, height=None
        )

        # Deregister provider
        unsub()
        await hass.async_block_till_done()
        assert camera_obj.webrtc_provider is None
        webrtc_get_image_mock.reset_mock()
        stream_mock.reset_mock()

        await hass.services.async_call(
            camera.DOMAIN,
            CameraService.SNAPSHOT,
            {
                TargetKey.ENTITY_ID: camera_obj.entity_id,
                CameraServiceArgument.FILENAME: "/test/snapshot.jpg",
            },
            blocking=True,
        )
        stream_mock.async_get_image.assert_called_once()
        webrtc_get_image_mock.assert_not_called()


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_provider_change_register_unregister_called(
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
) -> None:
    """Test that register and unregister are called when provider support changes."""
    camera_obj, _ = register_provider_and_get_camera
    provider = camera_obj.webrtc_provider
    assert isinstance(provider, SomeTestProvider)

    with (
        patch.object(
            provider, "async_unregister_camera", AsyncMock()
        ) as mock_unregister,
        patch.object(provider, "async_register_camera", AsyncMock()) as mock_register,
    ):
        # Make provider unsupported
        provider._is_supported = False
        await camera_obj.async_refresh_providers()
        assert camera_obj.webrtc_provider is None

        # Verify unregister was called
        mock_unregister.assert_called_once_with(camera_obj)
        mock_register.assert_not_called()

        # Make provider supported again
        mock_unregister.reset_mock()
        provider._is_supported = True
        await camera_obj.async_refresh_providers()
        assert camera_obj.webrtc_provider is provider

        # Verify register was called
        mock_register.assert_called_once_with(camera_obj)
        mock_unregister.assert_not_called()


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_provider_refresh_during_unregister_keeps_provider(
    hass: HomeAssistant,
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
) -> None:
    """Test a refresh during an in-flight unregister keeps the provider."""
    camera_obj, _ = register_provider_and_get_camera
    provider = camera_obj.webrtc_provider
    assert isinstance(provider, SomeTestProvider)

    unregister_started = asyncio.Event()
    release_unregister = asyncio.Event()

    async def slow_unregister(camera: Camera) -> None:
        unregister_started.set()
        await release_unregister.wait()

    with (
        patch.object(provider, "async_unregister_camera", side_effect=slow_unregister),
        patch.object(provider, "async_register_camera", AsyncMock()) as mock_register,
    ):
        provider._is_supported = False
        lose = hass.async_create_task(camera_obj.async_refresh_providers())
        await unregister_started.wait()

        provider._is_supported = True
        regain = hass.async_create_task(camera_obj.async_refresh_providers())
        await asyncio.sleep(0)

        release_unregister.set()
        await lose
        await regain

    assert camera_obj.webrtc_provider is provider
    mock_register.assert_called_once_with(camera_obj)


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_provider_refresh_after_removal_skipped(
    hass: HomeAssistant,
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
) -> None:
    """Test a refresh queued behind an unregister is skipped once removal starts."""
    camera_obj, _ = register_provider_and_get_camera
    provider = camera_obj.webrtc_provider
    assert isinstance(provider, SomeTestProvider)

    unregister_started = asyncio.Event()
    release_unregister = asyncio.Event()

    async def slow_unregister(camera: Camera) -> None:
        unregister_started.set()
        await release_unregister.wait()

    with (
        patch.object(provider, "async_unregister_camera", side_effect=slow_unregister),
        patch.object(provider, "async_register_camera", AsyncMock()) as mock_register,
    ):
        provider._is_supported = False
        lose = hass.async_create_task(camera_obj.async_refresh_providers())
        await unregister_started.wait()

        provider._is_supported = True
        regain = hass.async_create_task(camera_obj.async_refresh_providers())
        remove = hass.async_create_task(camera_obj.async_remove())
        await asyncio.sleep(0)

        release_unregister.set()
        await lose
        await regain
        await remove

    assert camera_obj.webrtc_provider is None
    mock_register.assert_not_called()


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_provider_refresh_stale_discovery_skipped(
    hass: HomeAssistant,
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
) -> None:
    """Test a refresh whose discovery finishes after a newer refresh is skipped."""
    camera_obj, _ = register_provider_and_get_camera
    provider = camera_obj.webrtc_provider
    assert isinstance(provider, SomeTestProvider)

    release_stale = asyncio.Event()
    calls = 0

    async def stream_source() -> str | None:
        nonlocal calls
        calls += 1
        if calls == 1:
            await release_stale.wait()
            return None
        return "rtsp://127.0.0.1/stream"

    with (
        patch.object(camera_obj, "stream_source", side_effect=stream_source),
        patch.object(
            provider, "async_unregister_camera", AsyncMock()
        ) as mock_unregister,
    ):
        stale = hass.async_create_task(camera_obj.async_refresh_providers())
        await asyncio.sleep(0)
        await camera_obj.async_refresh_providers()

        release_stale.set()
        await stale

    assert camera_obj.webrtc_provider is provider
    mock_unregister.assert_not_called()


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_provider_refresh_stalled_stream_source_allows_removal(
    hass: HomeAssistant,
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
) -> None:
    """Test a refresh waiting on a stalled stream source does not block removal."""
    camera_obj, _ = register_provider_and_get_camera
    provider = camera_obj.webrtc_provider
    assert isinstance(provider, SomeTestProvider)

    with (
        patch.object(camera_obj, "stream_source", side_effect=asyncio.Event().wait),
        patch.object(
            provider, "async_unregister_camera", AsyncMock()
        ) as mock_unregister,
    ):
        refresh = hass.async_create_task(camera_obj.async_refresh_providers())
        await asyncio.sleep(0)
        async with asyncio.timeout(1):
            await camera_obj.async_remove()

        refresh.cancel()
        with pytest.raises(asyncio.CancelledError):
            await refresh

    assert camera_obj.webrtc_provider is None
    mock_unregister.assert_called_once_with(camera_obj)


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_provider_refresh_failed_newer_discovery_keeps_older_result(
    hass: HomeAssistant,
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
) -> None:
    """Test a newer refresh failing its discovery does not drop an older result."""
    camera_obj, _ = register_provider_and_get_camera
    provider = camera_obj.webrtc_provider
    assert isinstance(provider, SomeTestProvider)

    release_older = asyncio.Event()
    calls = 0

    async def stream_source() -> str | None:
        nonlocal calls
        calls += 1
        if calls == 1:
            await release_older.wait()
            return None
        raise HomeAssistantError("boom")

    with (
        patch.object(camera_obj, "stream_source", side_effect=stream_source),
        patch.object(
            provider, "async_unregister_camera", AsyncMock()
        ) as mock_unregister,
    ):
        older = hass.async_create_task(camera_obj.async_refresh_providers())
        await asyncio.sleep(0)
        with pytest.raises(HomeAssistantError):
            await camera_obj.async_refresh_providers()

        release_older.set()
        await older

    assert camera_obj.webrtc_provider is None
    mock_unregister.assert_called_once_with(camera_obj)


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
@pytest.mark.parametrize(
    "side_effect",
    [HomeAssistantError("boom"), ValueError("boom")],
    ids=["home_assistant_error", "unexpected_error"],
)
async def test_provider_register_error_does_not_propagate(
    hass: HomeAssistant,
    side_effect: Exception,
) -> None:
    """Test a failing register callback does not prevent provider assignment."""
    provider = SomeTestProvider()
    with patch.object(
        provider, "async_register_camera", AsyncMock(side_effect=side_effect)
    ) as mock_register:
        async_register_webrtc_provider(hass, provider)
        await hass.async_block_till_done()

    camera_obj = get_camera_from_entity_id(hass, "camera.demo_camera")
    mock_register.assert_any_call(camera_obj)
    assert camera_obj.webrtc_provider is provider


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
@pytest.mark.parametrize(
    "side_effect",
    [HomeAssistantError("boom"), ValueError("boom")],
    ids=["home_assistant_error", "unexpected_error"],
)
async def test_provider_unregister_error_does_not_propagate(
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
    side_effect: Exception,
) -> None:
    """Test a failing unregister callback does not break camera removal."""
    camera_obj, _ = register_provider_and_get_camera

    with patch.object(
        camera_obj.webrtc_provider,
        "async_unregister_camera",
        AsyncMock(side_effect=side_effect),
    ) as mock_unregister:
        await camera_obj.async_remove()

    mock_unregister.assert_called_once_with(camera_obj)
    assert camera_obj.webrtc_provider is None


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
async def test_camera_prefs_update_calls_provider_callback(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
) -> None:
    """Test that async_on_camera_prefs_update is called when prefs are updated."""
    camera_obj, _ = register_provider_and_get_camera
    # Patch the callback method
    with patch.object(
        camera_obj.webrtc_provider,
        "async_on_camera_prefs_update",
        AsyncMock(),
    ) as mock_prefs_update:
        # Update camera preferences through WebSocket
        client = await hass_ws_client(hass)
        await client.send_json_auto_id(
            {
                "type": "camera/update_prefs",
                "entity_id": "camera.demo_camera",
                "preload_stream": True,
            }
        )
        msg = await client.receive_json()

        # Assert preference was updated
        assert msg["success"]
        assert msg["result"][PREF_PRELOAD_STREAM] is True

        # Verify callback was called
        mock_prefs_update.assert_called_once_with(camera_obj)

        # Update another preference
        mock_prefs_update.reset_mock()
        await client.send_json_auto_id(
            {
                "type": "camera/update_prefs",
                "entity_id": "camera.demo_camera",
                "preload_stream": False,
            }
        )
        msg = await client.receive_json()

        assert msg["success"]
        assert msg["result"][PREF_PRELOAD_STREAM] is False

        # Verify callback was called again
        mock_prefs_update.assert_called_once_with(camera_obj)


@pytest.mark.usefixtures("mock_camera", "mock_stream_source")
@pytest.mark.parametrize(
    "side_effect",
    [HomeAssistantError("boom"), ValueError("boom")],
    ids=["home_assistant_error", "unexpected_error"],
)
async def test_camera_prefs_update_provider_callback_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    register_provider_and_get_camera: tuple[Camera, Callable[[], None]],
    side_effect: Exception,
) -> None:
    """Test prefs update succeeds even if the provider callback raises."""
    camera_obj, _ = register_provider_and_get_camera

    with patch.object(
        camera_obj.webrtc_provider,
        "async_on_camera_prefs_update",
        AsyncMock(side_effect=side_effect),
    ) as mock_prefs_update:
        client = await hass_ws_client(hass)
        await client.send_json_auto_id(
            {
                "type": "camera/update_prefs",
                "entity_id": "camera.demo_camera",
                "preload_stream": True,
            }
        )
        msg = await client.receive_json()

    # The preferences are persisted despite the provider callback failing
    assert msg["success"]
    assert msg["result"][PREF_PRELOAD_STREAM] is True
    mock_prefs_update.assert_called_once_with(camera_obj)


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(CameraServiceArgument.FILENAME, "ATTR_", id="ATTR_FILENAME"),
        pytest.param(CameraServiceArgument.DURATION, "CONF_", id="CONF_DURATION"),
        pytest.param(CameraServiceArgument.LOOKBACK, "CONF_", id="CONF_LOOKBACK"),
        pytest.param(CameraServiceArgument.FORMAT, "ATTR_", id="ATTR_FORMAT"),
        pytest.param(
            CameraServiceArgument.MEDIA_PLAYER, "ATTR_", id="ATTR_MEDIA_PLAYER"
        ),
        pytest.param(CameraService.PLAY_STREAM, "SERVICE_", id="SERVICE_PLAY_STREAM"),
        pytest.param(CameraService.RECORD, "SERVICE_", id="SERVICE_RECORD"),
        pytest.param(CameraService.SNAPSHOT, "SERVICE_", id="SERVICE_SNAPSHOT"),
    ],
)
@pytest.mark.parametrize("module", [camera, camera.const])
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    replacement: StrEnum,
    constant_prefix: str,
    module: ModuleType,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, constant_prefix, "2028.2.0"
    )


@pytest.mark.parametrize(
    ("constant_name", "replacement_name", "replacement"),
    [
        pytest.param(
            "SERVICE_DISABLE_MOTION",
            "CameraService.DISABLE_MOTION_DETECTION",
            CameraService.DISABLE_MOTION_DETECTION,
            id="SERVICE_DISABLE_MOTION",
        ),
        pytest.param(
            "SERVICE_ENABLE_MOTION",
            "CameraService.ENABLE_MOTION_DETECTION",
            CameraService.ENABLE_MOTION_DETECTION,
            id="SERVICE_ENABLE_MOTION",
        ),
    ],
)
@pytest.mark.parametrize("module", [camera, camera.const])
def test_deprecated_renamed_constants(
    caplog: pytest.LogCaptureFixture,
    constant_name: str,
    replacement_name: str,
    replacement: CameraService,
    module: ModuleType,
) -> None:
    """Test deprecated constants that do not match the enum member name."""
    import_and_test_deprecated_constant(
        caplog, module, constant_name, replacement_name, replacement, "2028.2.0"
    )


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(CameraService.TURN_OFF, id="SERVICE_TURN_OFF"),
        pytest.param(CameraService.TURN_ON, id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture,
    replacement: CameraService,
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, camera, replacement, "SERVICE_", "2028.2.0"
    )


def test_deprecated_conf_filename(caplog: pytest.LogCaptureFixture) -> None:
    """Test the deprecated re-export of CONF_FILENAME."""
    import_and_test_deprecated_constant(
        caplog,
        camera,
        "CONF_FILENAME",
        "CameraServiceArgument.FILENAME",
        CameraServiceArgument.FILENAME,
        "2028.2.0",
    )
