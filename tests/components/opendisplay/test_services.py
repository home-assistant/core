"""Test the OpenDisplay upload_image service."""

import asyncio
from collections.abc import Generator
import io
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from opendisplay import (
    AuthenticationFailedError,
    AuthenticationRequiredError,
    BLEConnectionError,
    DitherMode,
    DriveModeSubstitutedError,
    Sec2KeyRequiredError,
)
from PIL import Image as PILImage
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant import config_entries
from homeassistant.components.media_source import MediaImage
from homeassistant.components.opendisplay.const import CONF_ENCRYPTION_KEY, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from . import ENCRYPTION_KEY


@pytest.fixture(autouse=True)
async def setup_entry(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Set up the config entry for service tests."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def mock_upload_device(mock_opendisplay_device: MagicMock) -> MagicMock:
    """Return the mock device for upload service tests."""
    return mock_opendisplay_device


@pytest.fixture
def mock_resolve_media(tmp_path: Path) -> Generator[MagicMock]:
    """Mock async_resolve_media to return a local test image."""
    image_path = tmp_path / "test.png"
    PILImage.new("RGB", (10, 10)).save(image_path)
    mock_media = MagicMock()
    mock_media.path = image_path
    with patch(
        "homeassistant.components.opendisplay.services.async_resolve_media",
        return_value=mock_media,
    ):
        yield mock_media


def _device_id(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> str:
    """Return the device registry ID for the config entry."""
    registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(registry, mock_config_entry.entry_id)
    assert devices
    return devices[0].id


async def test_upload_image_local_file(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test successful upload from a local file with tone compression."""
    device_id = _device_id(hass, mock_config_entry)

    await hass.services.async_call(
        DOMAIN,
        "upload_image",
        {
            "device_id": device_id,
            "image": {
                "media_content_id": "media-source://local/test.png",
                "media_content_type": "image/png",
            },
            "tone_compression": 50,
        },
        blocking=True,
    )

    mock_upload_device.legacy.upload_image.assert_called_once()
    assert mock_upload_device.legacy.upload_image.call_args.kwargs["tone"] == 0.5


async def test_upload_image_remote_url(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test successful upload from a remote URL."""
    device_id = _device_id(hass, mock_config_entry)

    image = PILImage.new("RGB", (10, 10))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    aioclient_mock.get("http://example.com/image.png", content=buf.getvalue())

    mock_media = MagicMock()
    mock_media.path = None
    mock_media.url = "http://example.com/image.png"

    with patch(
        "homeassistant.components.opendisplay.services.async_resolve_media",
        return_value=mock_media,
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )

    mock_upload_device.legacy.upload_image.assert_called_once()
    assert mock_upload_device.legacy.upload_image.call_args.kwargs["tone"] == 0.0


@pytest.mark.parametrize(
    "media_content_id",
    [
        pytest.param("media-source://image/image.collection", id="image_entity"),
        pytest.param("media-source://camera/camera.front_door", id="camera_entity"),
    ],
)
async def test_upload_image_from_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    media_content_id: str,
) -> None:
    """Test uploading a single image from an image or camera entity."""
    device_id = _device_id(hass, mock_config_entry)

    buf = io.BytesIO()
    PILImage.new("RGB", (10, 10)).save(buf, format="PNG")

    with (
        patch(
            "homeassistant.components.opendisplay.services.async_get_media_image",
            return_value=MediaImage(buf.getvalue(), "image/png"),
        ) as mock_get_image,
        patch(
            "homeassistant.components.opendisplay.services.async_resolve_media"
        ) as mock_resolve,
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": media_content_id,
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )

    mock_get_image.assert_awaited_once_with(hass, media_content_id)
    mock_resolve.assert_not_called()
    mock_upload_device.legacy.upload_image.assert_called_once()


async def test_upload_image_invalid_device_id(
    hass: HomeAssistant,
) -> None:
    """Test that an invalid device_id raises ServiceValidationError."""
    with pytest.raises(
        ServiceValidationError,
        match="Device with ID not-a-real-device-id was not found",
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": "not-a-real-device-id",
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )


async def test_upload_image_device_not_in_range(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that HomeAssistantError is raised if device is out of BLE range."""
    device_id = _device_id(hass, mock_config_entry)

    with (
        patch(
            "homeassistant.components.opendisplay.services.async_ble_device_from_address",
            return_value=None,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )


async def test_upload_image_ble_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opendisplay_device: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that HomeAssistantError is raised on BLE upload failure."""
    device_id = _device_id(hass, mock_config_entry)

    mock_opendisplay_device.__aenter__.side_effect = BLEConnectionError(
        "connection lost"
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )


async def test_upload_image_display_not_supported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opendisplay_device: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that a display the uploader cannot describe raises a clear error."""
    device_id = _device_id(hass, mock_config_entry)
    mock_opendisplay_device.legacy.capabilities = None

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "display_not_supported"
    mock_opendisplay_device.legacy.upload_image.assert_not_called()


async def test_upload_image_download_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test that HomeAssistantError is raised on media download failure."""
    device_id = _device_id(hass, mock_config_entry)

    aioclient_mock.get(
        "http://example.com/image.png",
        exc=aiohttp.ClientError("connection refused"),
    )

    mock_media = MagicMock()
    mock_media.path = None
    mock_media.url = "http://example.com/image.png"

    with (
        patch(
            "homeassistant.components.opendisplay.services.async_resolve_media",
            return_value=mock_media,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    ("dither_mode", "expected"),
    [
        ("none", DitherMode.NONE),
        ("burkes", DitherMode.BURKES),
        ("ordered", DitherMode.ORDERED),
        ("floyd_steinberg", DitherMode.FLOYD_STEINBERG),
        ("atkinson", DitherMode.ATKINSON),
        ("stucki", DitherMode.STUCKI),
        ("sierra", DitherMode.SIERRA),
        ("sierra_lite", DitherMode.SIERRA_LITE),
        ("jarvis_judice_ninke", DitherMode.JARVIS_JUDICE_NINKE),
    ],
)
async def test_upload_image_dither_modes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    mock_resolve_media: MagicMock,
    dither_mode: str,
    expected: DitherMode,
) -> None:
    """Test that each dither mode offered in services.yaml reaches the device."""
    device_id = _device_id(hass, mock_config_entry)

    await hass.services.async_call(
        DOMAIN,
        "upload_image",
        {
            "device_id": device_id,
            "image": {
                "media_content_id": "media-source://local/test.png",
                "media_content_type": "image/png",
            },
            "dither_mode": dither_mode,
        },
        blocking=True,
    )

    assert (
        mock_upload_device.legacy.upload_image.call_args.kwargs["dither_mode"]
        is expected
    )


@pytest.mark.parametrize(
    "field",
    ["dither_mode", "fit_mode", "refresh_mode"],
)
async def test_upload_image_invalid_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    field: str,
) -> None:
    """Test that invalid mode strings are rejected by the schema."""
    device_id = _device_id(hass, mock_config_entry)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
                field: "not_a_valid_value",
            },
            blocking=True,
        )


async def test_upload_image_cancels_previous_task(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that starting a new upload cancels an in-progress upload task."""
    device_id = _device_id(hass, mock_config_entry)

    prev_task = hass.async_create_task(asyncio.sleep(3600))
    mock_config_entry.runtime_data.upload_task = prev_task

    await hass.services.async_call(
        DOMAIN,
        "upload_image",
        {
            "device_id": device_id,
            "image": {
                "media_content_id": "media-source://local/test.png",
                "media_content_type": "image/png",
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert prev_task.cancelled()


async def test_upload_image_with_encryption_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that upload_image passes the encryption key to connect."""
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_ENCRYPTION_KEY: ENCRYPTION_KEY},
    )

    device_id = _device_id(hass, mock_config_entry)

    await hass.services.async_call(
        DOMAIN,
        "upload_image",
        {
            "device_id": device_id,
            "image": {
                "media_content_id": "media-source://local/test.png",
                "media_content_type": "image/png",
            },
        },
        blocking=True,
    )

    assert mock_connect.call_args.kwargs["encryption_key"] == bytes.fromhex(
        ENCRYPTION_KEY
    )


@pytest.mark.parametrize(
    "exception",
    [
        AuthenticationFailedError("wrong key"),
        AuthenticationRequiredError("auth required"),
        Sec2KeyRequiredError(1),
    ],
)
async def test_upload_image_auth_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opendisplay_device: MagicMock,
    mock_resolve_media: MagicMock,
    exception: Exception,
) -> None:
    """Test that auth errors during upload trigger a reauth flow."""
    device_id = _device_id(hass, mock_config_entry)

    mock_opendisplay_device.__aenter__.side_effect = exception

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(f["context"]["source"] == config_entries.SOURCE_REAUTH for f in flows)


async def test_upload_image_invalid_encryption_key_format(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_resolve_media: MagicMock,
) -> None:
    """Test malformed encryption key triggers reauth and error."""
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_ENCRYPTION_KEY: "not-valid-hex!"},
    )
    device_id = _device_id(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": {
                    "media_content_id": "media-source://local/test.png",
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(f["context"]["source"] == config_entries.SOURCE_REAUTH for f in flows)


IMAGE_DATA = {
    "media_content_id": "media-source://local/test.png",
    "media_content_type": "image/png",
}


async def test_upload_image_drive_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that a drive mode sends the image through the drive-mode path."""
    device_id = _device_id(hass, mock_config_entry)
    mock_upload_device.display.show = AsyncMock(return_value=None)

    await hass.services.async_call(
        DOMAIN,
        "upload_image",
        {
            "device_id": device_id,
            "image": IMAGE_DATA,
            "drive_mode": "gray4",
            "dither_mode": "none",
        },
        blocking=True,
    )

    mock_upload_device.display.drive_mode.assert_called_once_with("gray4")
    mock_upload_device.display.show.assert_awaited_once()
    kwargs = mock_upload_device.display.show.call_args.kwargs
    assert kwargs["mode"] == "gray4"
    assert kwargs["dither_mode"] is DitherMode.NONE
    mock_upload_device.legacy.upload_image.assert_not_called()


async def test_upload_image_empty_drive_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that an empty drive mode uses the default upload path."""
    device_id = _device_id(hass, mock_config_entry)

    await hass.services.async_call(
        DOMAIN,
        "upload_image",
        {
            "device_id": device_id,
            "image": IMAGE_DATA,
            "drive_mode": "",
            "tone_compression": 50,
        },
        blocking=True,
    )

    mock_upload_device.legacy.upload_image.assert_called_once()
    assert mock_upload_device.legacy.upload_image.call_args.kwargs["tone"] == 0.5
    mock_upload_device.display.drive_mode.assert_not_called()


async def test_upload_image_unknown_drive_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that a drive mode the device does not declare is reported clearly."""
    device_id = _device_id(hass, mock_config_entry)
    mock_upload_device.display.drive_mode.side_effect = ValueError("unknown")
    mock_upload_device.display.show = AsyncMock()
    mock_upload_device.profile.drive_mode_names = ("full", "gray4")

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {"device_id": device_id, "image": IMAGE_DATA, "drive_mode": "colour16"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "unknown_drive_mode"
    assert exc_info.value.translation_placeholders == {
        "drive_mode": "colour16",
        "available": "full, gray4",
    }
    mock_upload_device.display.show.assert_not_awaited()
    mock_upload_device.legacy.upload_image.assert_not_called()


async def test_upload_image_drive_mode_with_tone_compression(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connect: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that tone compression and a drive mode are rejected together."""
    device_id = _device_id(hass, mock_config_entry)
    mock_connect.reset_mock()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {
                "device_id": device_id,
                "image": IMAGE_DATA,
                "drive_mode": "gray4",
                "tone_compression": 50,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "drive_mode_tone_compression"
    mock_connect.assert_not_called()


async def test_upload_image_drive_mode_upload_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_upload_device: MagicMock,
    mock_resolve_media: MagicMock,
) -> None:
    """Test that a failed drive-mode upload raises upload_error."""
    device_id = _device_id(hass, mock_config_entry)
    mock_upload_device.display.show = AsyncMock(
        side_effect=DriveModeSubstitutedError("gray4", 0, 20)
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "upload_image",
            {"device_id": device_id, "image": IMAGE_DATA, "drive_mode": "gray4"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "upload_error"
