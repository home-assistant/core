"""Tests for OneDrive services."""

from collections.abc import Generator
from dataclasses import dataclass
import errno
import glob
import os
from pathlib import Path
import re
from typing import Any, cast
from unittest.mock import MagicMock, Mock, patch

from aioonedrive.exceptions import OneDriveException
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.onedrive.const import CONF_DELETE_PERMANENTLY, DOMAIN
from homeassistant.components.onedrive.services import (
    OneDriveService,
    OneDriveServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CommonServiceArgument
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from . import setup_integration

TEST_FILENAME = "doorbell_snapshot.jpg"
TEST_DESTINATION_PATH = "photos/snapshots/image.jpg"
DESTINATION_FOLDER = "TestFolder"


def _is_file(path: Path) -> bool:
    """Return True for concrete files, False for glob patterns."""
    return not glob.has_magic(str(path))


@dataclass
class MockUploadFile:
    """Dataclass used to configure the test with a fake file behavior."""

    content: bytes = b"image bytes"
    exists: bool = True
    is_allowed_path: bool = True
    size: int | None = None


@pytest.fixture(name="upload_file")
def upload_file_fixture() -> MockUploadFile:
    """Fixture to set up test configuration with a fake file."""
    return MockUploadFile()


@pytest.fixture(autouse=True)
def mock_upload_file(
    hass: HomeAssistant, upload_file: MockUploadFile
) -> Generator[None]:
    """Fixture that mocks out the file calls using the FakeFile fixture."""
    with (
        patch(
            "homeassistant.components.onedrive.services.Path.read_bytes",
            return_value=upload_file.content,
        ),
        patch(
            "homeassistant.components.onedrive.services.Path.exists",
            return_value=upload_file.exists,
        ),
        patch.object(
            hass.config, "is_allowed_path", return_value=upload_file.is_allowed_path
        ),
        patch("pathlib.Path.stat") as mock_stat,
    ):
        mock_stat.return_value = Mock()
        mock_stat.return_value.st_size = upload_file.size or len(upload_file.content)
        yield


async def test_upload_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test service call to upload content."""
    await setup_integration(hass, mock_config_entry)

    assert hass.services.has_service(DOMAIN, "upload")

    response = await hass.services.async_call(
        DOMAIN,
        OneDriveService.UPLOAD,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
            OneDriveServiceArgument.FILENAME: TEST_FILENAME,
            OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
        },
        blocking=True,
        return_response=True,
    )

    assert response
    assert response["files"]
    assert cast(list[dict[str, Any]], response["files"])[0]["id"] == "metadata_id"


async def test_upload_service_wildcard(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test service call to upload content using a wildcard pattern."""
    await setup_integration(hass, mock_config_entry)

    matched_files = ["image1.jpg", "image2.jpg"]
    with (
        patch(
            "homeassistant.components.onedrive.services.glob.glob",
            return_value=matched_files,
        ) as mock_glob,
        patch(
            "homeassistant.components.onedrive.services.Path.is_file",
            autospec=True,
            side_effect=_is_file,
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: "/config/www/*.jpg",
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
        )

    mock_glob.assert_called_once_with("*.jpg", root_dir="/config/www", recursive=True)
    assert mock_onedrive_client.upload_file.call_count == len(matched_files)
    uploaded_names = [
        call.args[1] for call in mock_onedrive_client.upload_file.call_args_list
    ]
    assert uploaded_names == ["image1.jpg", "image2.jpg"]


async def test_upload_service_wildcard_recursive(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test service call to upload content using a recursive wildcard pattern."""
    await setup_integration(hass, mock_config_entry)

    matched_files = ["image1.jpg", "sub/image2.jpg"]
    with (
        patch(
            "homeassistant.components.onedrive.services.glob.glob",
            return_value=matched_files,
        ) as mock_glob,
        patch(
            "homeassistant.components.onedrive.services.Path.is_file",
            autospec=True,
            side_effect=_is_file,
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: "/config/www/**/*.jpg",
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
        )

    mock_glob.assert_called_once_with(
        "**/*.jpg", root_dir="/config/www", recursive=True
    )
    assert mock_onedrive_client.upload_file.call_count == len(matched_files)
    # the "sub" subfolder is created under the destination folder
    created_folders = [
        call.args[1] for call in mock_onedrive_client.create_folder.call_args_list
    ]
    assert "sub" in created_folders
    # the nested file keeps its base name and is routed through the subfolder
    uploaded_names = [
        call.args[1] for call in mock_onedrive_client.upload_file.call_args_list
    ]
    assert uploaded_names == ["image1.jpg", "image2.jpg"]


async def test_upload_service_wildcard_no_match(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test upload service call with a wildcard pattern that matches no files."""
    await setup_integration(hass, mock_config_entry)

    pattern = "/config/www/*.jpg"
    with (
        patch(
            "homeassistant.components.onedrive.services.glob.glob",
            return_value=[],
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: pattern,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "no_files_match_pattern"
    assert pattern in exc_info.value.translation_placeholders["patterns"]


@pytest.mark.parametrize("upload_file", [MockUploadFile(is_allowed_path=False)])
async def test_upload_service_wildcard_base_not_allowed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a wildcard base directory outside the allowlist is rejected."""
    await setup_integration(hass, mock_config_entry)

    with (
        patch(
            "homeassistant.components.onedrive.services.glob.glob",
        ) as mock_glob,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: "/config/www/*.jpg",
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "no_access_to_path"
    assert exc_info.value.translation_placeholders["filename"] == "/config/www"
    # globbing must not run for a base directory outside the allowlist
    mock_glob.assert_not_called()


async def test_upload_service_no_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test service call to upload content without response."""
    await setup_integration(hass, mock_config_entry)

    assert hass.services.has_service(DOMAIN, "upload")

    response = await hass.services.async_call(
        DOMAIN,
        OneDriveService.UPLOAD,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
            OneDriveServiceArgument.FILENAME: TEST_FILENAME,
            OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
        },
        blocking=True,
    )

    assert response is None


async def test_upload_service_config_entry_not_found(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test upload service call with a config entry that does not exist."""
    await setup_integration(hass, mock_config_entry)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: "invalid-config-entry-id",
                OneDriveServiceArgument.FILENAME: TEST_FILENAME,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "service_config_entry_not_found"


async def test_config_entry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test upload service call with a config entry that is not loaded."""
    await setup_integration(hass, mock_config_entry)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: TEST_FILENAME,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "service_config_entry_not_loaded"


@pytest.mark.parametrize("upload_file", [MockUploadFile(is_allowed_path=False)])
async def test_path_is_not_allowed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test upload service call with a filename path that is not allowed."""
    await setup_integration(hass, mock_config_entry)
    with (
        pytest.raises(HomeAssistantError, match="no access to path"),
    ):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: TEST_FILENAME,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("upload_file", [MockUploadFile(exists=False)])
async def test_filename_does_not_exist(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test upload service call with a filename path that does not exist."""
    await setup_integration(hass, mock_config_entry)
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: TEST_FILENAME,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "filenames_do_not_exist"
    assert TEST_FILENAME in exc_info.value.translation_placeholders["filenames"]


@pytest.mark.parametrize("upload_file", [MockUploadFile(exists=False)])
async def test_multiple_filenames_do_not_exist(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test upload service reports all missing files, not just the first one."""
    await setup_integration(hass, mock_config_entry)
    second_filename = "other_snapshot.jpg"
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: [TEST_FILENAME, second_filename],
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "filenames_do_not_exist"
    assert TEST_FILENAME in exc_info.value.translation_placeholders["filenames"]
    assert second_filename in exc_info.value.translation_placeholders["filenames"]


async def test_upload_service_fails_upload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test service call to upload content."""
    await setup_integration(hass, mock_config_entry)
    mock_onedrive_client.upload_file.side_effect = OneDriveException("error")

    with pytest.raises(HomeAssistantError, match="Failed to upload"):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: TEST_FILENAME,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("upload_file", [MockUploadFile(size=260 * 1024 * 1024)])
async def test_upload_size_limit(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test upload service call with a filename path that does not exist."""
    await setup_integration(hass, mock_config_entry)
    with pytest.raises(
        HomeAssistantError,
        match=re.escape(f"`{TEST_FILENAME}` is too large (272629760 > 262144000)"),
    ):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: TEST_FILENAME,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize("method", ["stat", "read_bytes"])
@pytest.mark.parametrize(
    ("error_no", "translation_key"),
    [
        pytest.param(errno.ENOENT, "os_read_not_found", id="not_found"),
        pytest.param(errno.EACCES, "os_read_permission_denied", id="permission"),
        pytest.param(errno.EISDIR, "os_read_is_directory", id="is_directory"),
        pytest.param(errno.EIO, "os_read_error", id="fallback"),
    ],
)
async def test_upload_file_read_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    method: str,
    error_no: int,
    translation_key: str,
) -> None:
    """Test that a file read error raises a translated error."""
    await setup_integration(hass, mock_config_entry)
    with (
        patch.object(
            Path, method, side_effect=OSError(error_no, os.strerror(error_no))
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: TEST_FILENAME,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )

    assert exc_info.value.translation_domain == "homeassistant"
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"path": TEST_FILENAME}


async def test_create_album_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test service call when folder creation fails."""
    await setup_integration(hass, mock_config_entry)
    assert hass.services.has_service(DOMAIN, "upload")

    mock_onedrive_client.create_folder.side_effect = OneDriveException()

    with pytest.raises(HomeAssistantError, match="Failed to create folder"):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.UPLOAD,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.FILENAME: TEST_FILENAME,
                OneDriveServiceArgument.DESTINATION_FOLDER: DESTINATION_FOLDER,
            },
            blocking=True,
            return_response=True,
        )


async def test_delete_service_config_entry_not_found(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test delete service call with a config entry that does not exist."""
    await setup_integration(hass, mock_config_entry)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.DELETE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: "invalid-config-entry-id",
                OneDriveServiceArgument.DESTINATION_PATH: [TEST_DESTINATION_PATH],
            },
            blocking=True,
        )
    assert err.value.translation_key == "service_config_entry_not_found"


async def test_delete_service_config_entry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test delete service call with a config entry that is not loaded."""
    await setup_integration(hass, mock_config_entry)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.DELETE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.DESTINATION_PATH: [TEST_DESTINATION_PATH],
            },
            blocking=True,
        )
    assert err.value.translation_key == "service_config_entry_not_loaded"


@pytest.mark.parametrize(
    ("destination_path", "encoded_path"),
    [
        (TEST_DESTINATION_PATH, TEST_DESTINATION_PATH),
        ("photos/50%20 #1.jpg", "photos/50%2520%20%231.jpg"),
    ],
)
async def test_delete_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
    destination_path: str,
    encoded_path: str,
) -> None:
    """Test delete service call removes the remote file."""
    await setup_integration(hass, mock_config_entry)

    assert hass.services.has_service(DOMAIN, OneDriveService.DELETE)

    await hass.services.async_call(
        DOMAIN,
        OneDriveService.DELETE,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
            OneDriveServiceArgument.DESTINATION_PATH: [destination_path],
        },
        blocking=True,
    )

    mock_onedrive_client.delete_drive_item.assert_called_once()
    call_args = mock_onedrive_client.delete_drive_item.call_args
    assert call_args.args[0] == f"id:/{encoded_path}:"
    assert call_args.args[1] is False


async def test_delete_service_delete_permanently(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test delete service passes delete_permanently=True when option is set."""
    await setup_integration(hass, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_DELETE_PERMANENTLY: True}
    )

    await hass.services.async_call(
        DOMAIN,
        OneDriveService.DELETE,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
            OneDriveServiceArgument.DESTINATION_PATH: [TEST_DESTINATION_PATH],
        },
        blocking=True,
    )

    call_args = mock_onedrive_client.delete_drive_item.call_args
    assert call_args.args[0] == f"id:/{TEST_DESTINATION_PATH}:"
    assert call_args.args[1] is True


async def test_delete_service_multiple_files(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test delete service removes multiple remote files in parallel."""
    await setup_integration(hass, mock_config_entry)
    second_path = "photos/snapshots/image2.jpg"

    await hass.services.async_call(
        DOMAIN,
        OneDriveService.DELETE,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
            OneDriveServiceArgument.DESTINATION_PATH: [
                TEST_DESTINATION_PATH,
                second_path,
            ],
        },
        blocking=True,
    )

    assert mock_onedrive_client.delete_drive_item.call_count == 2
    called_paths = {
        c.args[0] for c in mock_onedrive_client.delete_drive_item.call_args_list
    }
    assert called_paths == {
        f"id:/{TEST_DESTINATION_PATH}:",
        f"id:/{second_path}:",
    }


async def test_delete_service_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test delete service raises HomeAssistantError on OneDriveException."""
    await setup_integration(hass, mock_config_entry)
    mock_onedrive_client.delete_drive_item.side_effect = OneDriveException("api error")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.DELETE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.DESTINATION_PATH: [TEST_DESTINATION_PATH],
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "delete_error"
    assert TEST_DESTINATION_PATH in exc_info.value.translation_placeholders["paths"]


async def test_delete_service_multiple_files_all_fail(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test delete service aggregates errors from multiple failed deletions."""
    await setup_integration(hass, mock_config_entry)
    second_path = "photos/snapshots/image2.jpg"
    mock_onedrive_client.delete_drive_item.side_effect = [
        OneDriveException("error one"),
        OneDriveException("error two"),
    ]

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.DELETE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.DESTINATION_PATH: [
                    TEST_DESTINATION_PATH,
                    second_path,
                ],
            },
            blocking=True,
        )

    assert mock_onedrive_client.delete_drive_item.call_count == 2
    assert isinstance(exc_info.value.__cause__, ExceptionGroup)
    assert len(exc_info.value.__cause__.exceptions) == 2
    assert TEST_DESTINATION_PATH in exc_info.value.translation_placeholders["paths"]
    assert second_path in exc_info.value.translation_placeholders["paths"]


async def test_delete_service_multiple_files_partial_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test delete service attempts all deletions before raising on partial failure."""
    await setup_integration(hass, mock_config_entry)
    second_path = "photos/snapshots/image2.jpg"
    mock_onedrive_client.delete_drive_item.side_effect = [
        None,
        OneDriveException("error two"),
    ]

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.DELETE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.DESTINATION_PATH: [
                    TEST_DESTINATION_PATH,
                    second_path,
                ],
            },
            blocking=True,
        )

    assert mock_onedrive_client.delete_drive_item.call_count == 2
    called_paths = {
        c.args[0] for c in mock_onedrive_client.delete_drive_item.call_args_list
    }
    assert called_paths == {
        f"id:/{TEST_DESTINATION_PATH}:",
        f"id:/{second_path}:",
    }
    assert exc_info.value.translation_key == "delete_error"
    assert second_path in exc_info.value.translation_placeholders["paths"]


async def test_delete_service_get_approot_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_onedrive_client: MagicMock,
) -> None:
    """Test delete service raises HomeAssistantError when get_approot fails."""
    await setup_integration(hass, mock_config_entry)
    mock_onedrive_client.get_approot.side_effect = OneDriveException("network error")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.DELETE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.DESTINATION_PATH: [TEST_DESTINATION_PATH],
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "connection_error"


async def test_delete_empty_destination_path(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test delete service raises when destination_path is an empty list."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.DELETE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.DESTINATION_PATH: [],
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "/",
        "//",
        "photos/../secrets",
        "photos/file:name.jpg",
        "../escape",
    ],
)
async def test_delete_invalid_destination_path(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    bad_path: str,
) -> None:
    """Test delete service raises HomeAssistantError for invalid destination paths."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError, match="Invalid destination path"):
        await hass.services.async_call(
            DOMAIN,
            OneDriveService.DELETE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_config_entry.entry_id,
                OneDriveServiceArgument.DESTINATION_PATH: bad_path,
            },
            blocking=True,
        )
