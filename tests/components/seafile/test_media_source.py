"""Test the Seafile media source."""

from unittest.mock import AsyncMock

from aioseafile import (
    DirectoryListing,
    SeafileConnectionError,
    SeafileError,
    SeafileNotFoundError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion
import yarl

from homeassistant.components.media_player import BrowseError
from homeassistant.components.media_source import (
    URI_SCHEME,
    Unresolvable,
    async_browse_media,
    async_resolve_media,
)
from homeassistant.components.seafile.const import (
    CONF_LIBRARY_ID,
    DOMAIN,
    SUBENTRY_TYPE_LIBRARY,
)
from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import ACCOUNT_EMAIL, ENCRYPTED_LIBRARY_ID, LIBRARY_ID, TOKEN, URL

MEDIA_ROOT = f"{URI_SCHEME}{DOMAIN}"
OTHER_ACCOUNT = "admin@auth.local"
LIBRARY = f"{MEDIA_ROOT}/{ACCOUNT_EMAIL}/{LIBRARY_ID}"
DOWNLOAD_LINK = f"{URL}/seafhttp/files/token/song.mp3"


@pytest.fixture(autouse=True)
async def setup_media_source(hass: HomeAssistant) -> None:
    """Set up the media source component."""
    assert await async_setup_component(hass, "media_source", {})


@pytest.fixture
def mock_directory(mock_seafile_client: AsyncMock) -> AsyncMock:
    """Return a directory with media, other files and subdirectories."""
    mock_seafile_client.get_directory.return_value = DirectoryListing.from_dict(
        {
            "dirent_list": [
                {"type": dirent_type, "id": "0" * 40, "name": name, "mtime": 0}
                for dirent_type, name in (
                    ("file", "song ü.mp3"),
                    ("dir", "Videos"),
                    ("file", "clip.mp4"),
                    ("file", "photo.jpg"),
                    ("file", "notes.txt"),
                    ("file", "no extension"),
                    ("file", ".hidden.mp3"),
                    ("dir", "Älbum"),
                )
            ]
        }
    )
    mock_seafile_client.get_download_link.return_value = yarl.URL(DOWNLOAD_LINK)
    return mock_seafile_client


def _account(unique_id: str, libraries: dict[str, str]) -> MockConfigEntry:
    """Return the config entry of an account with the given libraries."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"{unique_id} (seafile.example.com)",
        data={CONF_URL: URL, CONF_TOKEN: TOKEN, CONF_VERIFY_SSL: True},
        unique_id=unique_id,
        subentries_data=[
            ConfigSubentryDataWithId(
                data={CONF_LIBRARY_ID: library_id},
                subentry_type=SUBENTRY_TYPE_LIBRARY,
                title=title,
                subentry_id=f"{library_id}-subentry-id",
                unique_id=library_id,
            )
            for library_id, title in libraries.items()
        ],
    )


@pytest.mark.usefixtures("mock_seafile_client")
async def test_browse_single_account(hass: HomeAssistant) -> None:
    """Test the root shows the libraries that still exist when there is one account."""
    await setup_integration(
        hass,
        _account(
            ACCOUNT_EMAIL, {LIBRARY_ID: "Documents", "deleted-library-id": "Deleted"}
        ),
    )

    browse = await async_browse_media(hass, MEDIA_ROOT)

    assert browse.title == "Seafile"
    assert browse.identifier == ACCOUNT_EMAIL
    assert [(child.identifier, child.title) for child in browse.children] == [
        (f"{ACCOUNT_EMAIL}/{LIBRARY_ID}", "Documents")
    ]


@pytest.mark.usefixtures("mock_seafile_client")
async def test_browse_multiple_accounts(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the root shows the accounts when there is more than one."""
    await setup_integration(hass, mock_config_entry)
    await setup_integration(
        hass, _account(OTHER_ACCOUNT, {ENCRYPTED_LIBRARY_ID: "Vault"})
    )

    browse = await async_browse_media(hass, MEDIA_ROOT)

    assert browse.title == "Seafile"
    assert browse.identifier is None
    assert [(child.identifier, child.title) for child in browse.children] == [
        (ACCOUNT_EMAIL, mock_config_entry.title),
        (OTHER_ACCOUNT, f"{OTHER_ACCOUNT} (seafile.example.com)"),
    ]

    browse = await async_browse_media(hass, f"{MEDIA_ROOT}/{OTHER_ACCOUNT}")

    assert browse.title == f"{OTHER_ACCOUNT} (seafile.example.com)"
    assert [(child.identifier, child.title) for child in browse.children] == [
        (f"{OTHER_ACCOUNT}/{ENCRYPTED_LIBRARY_ID}", "Vault")
    ]


async def test_browse_library(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_directory: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test browsing a library shows directories and media files."""
    await setup_integration(hass, mock_config_entry)

    browse = await async_browse_media(hass, LIBRARY)

    mock_directory.get_directory.assert_awaited_once_with(LIBRARY_ID, "/")
    assert browse.as_dict() == snapshot


async def test_browse_directory(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_directory: AsyncMock,
) -> None:
    """Test browsing a directory with special characters in its path."""
    await setup_integration(hass, mock_config_entry)

    browse = await async_browse_media(hass, f"{LIBRARY}/Mÿ Music/Live #1")

    mock_directory.get_directory.assert_awaited_once_with(
        LIBRARY_ID, "/Mÿ Music/Live #1"
    )
    assert browse.title == "Live #1"
    assert browse.identifier == f"{ACCOUNT_EMAIL}/{LIBRARY_ID}/Mÿ Music/Live #1"
    assert browse.children[0].identifier == (
        f"{ACCOUNT_EMAIL}/{LIBRARY_ID}/Mÿ Music/Live #1/Videos"
    )


@pytest.mark.parametrize(
    ("exception", "translation_key"),
    [
        (SeafileNotFoundError("Not found"), "media_not_found"),
        (SeafileConnectionError("Connection failed"), "api_error"),
    ],
)
async def test_browse_directory_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_seafile_client: AsyncMock,
    exception: SeafileError,
    translation_key: str,
) -> None:
    """Test errors while listing a directory."""
    await setup_integration(hass, mock_config_entry)
    mock_seafile_client.get_directory.side_effect = exception

    with pytest.raises(BrowseError) as exc_info:
        await async_browse_media(hass, f"{LIBRARY}/Music")

    assert exc_info.value.translation_key == translation_key


@pytest.mark.usefixtures("mock_seafile_client")
@pytest.mark.parametrize(
    ("media_content_id", "translation_key"),
    [
        (f"{MEDIA_ROOT}/{OTHER_ACCOUNT}", "account_not_loaded"),
        (
            f"{MEDIA_ROOT}/{ACCOUNT_EMAIL}/{ENCRYPTED_LIBRARY_ID}",
            "library_not_configured",
        ),
        (f"{MEDIA_ROOT}/{ACCOUNT_EMAIL}//Music", "library_not_configured"),
    ],
)
async def test_browse_invalid_identifier(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    media_content_id: str,
    translation_key: str,
) -> None:
    """Test browsing an account or library that is not set up."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(BrowseError) as exc_info:
        await async_browse_media(hass, media_content_id)

    assert exc_info.value.translation_key == translation_key


@pytest.mark.usefixtures("mock_seafile_client")
async def test_browse_account_not_loaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test browsing an account whose config entry is not loaded."""
    await setup_integration(hass, mock_config_entry)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    browse = await async_browse_media(hass, MEDIA_ROOT)
    assert browse.children == []

    with pytest.raises(BrowseError) as exc_info:
        await async_browse_media(hass, LIBRARY)

    assert exc_info.value.translation_key == "account_not_loaded"


@pytest.mark.parametrize(
    ("path", "mime_type"),
    [
        ("/Mÿ Music/song #1.mp3", "audio/mpeg"),
        ("/clip.mp4", "video/mp4"),
        ("/photo.JPG", "image/jpeg"),
    ],
)
async def test_resolve_media(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_directory: AsyncMock,
    path: str,
    mime_type: str,
) -> None:
    """Test resolving a file to a download link."""
    await setup_integration(hass, mock_config_entry)

    media = await async_resolve_media(hass, f"{LIBRARY}{path}", None)

    mock_directory.get_download_link.assert_awaited_once_with(
        LIBRARY_ID, path, reuse=True
    )
    assert media.url == DOWNLOAD_LINK
    assert media.mime_type == mime_type


@pytest.mark.usefixtures("mock_seafile_client")
@pytest.mark.parametrize(
    ("media_content_id", "translation_key"),
    [
        (f"{LIBRARY}/notes.txt", "not_a_media_file"),
        (f"{LIBRARY}/Music", "not_a_media_file"),
        (f"{MEDIA_ROOT}/{ACCOUNT_EMAIL}", "not_a_media_file"),
        (f"{MEDIA_ROOT}/{OTHER_ACCOUNT}/{LIBRARY_ID}/song.mp3", "account_not_loaded"),
        (
            f"{MEDIA_ROOT}/{ACCOUNT_EMAIL}/{ENCRYPTED_LIBRARY_ID}/song.mp3",
            "library_not_configured",
        ),
    ],
)
async def test_resolve_invalid_identifier(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    media_content_id: str,
    translation_key: str,
) -> None:
    """Test resolving something that is not a media file of a configured library."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(Unresolvable) as exc_info:
        await async_resolve_media(hass, media_content_id, None)

    assert exc_info.value.translation_key == translation_key


@pytest.mark.parametrize(
    ("exception", "translation_key"),
    [
        (SeafileNotFoundError("Not found"), "media_not_found"),
        (SeafileConnectionError("Connection failed"), "api_error"),
    ],
)
async def test_resolve_media_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_seafile_client: AsyncMock,
    exception: SeafileError,
    translation_key: str,
) -> None:
    """Test errors while requesting a download link."""
    await setup_integration(hass, mock_config_entry)
    mock_seafile_client.get_download_link.side_effect = exception

    with pytest.raises(Unresolvable) as exc_info:
        await async_resolve_media(hass, f"{LIBRARY}/song.mp3", None)

    assert exc_info.value.translation_key == translation_key
