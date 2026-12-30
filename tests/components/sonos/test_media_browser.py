"""Tests for the Sonos Media Browser."""

from collections.abc import Callable, Coroutine
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from soco.data_structures import DidlMusicTrack, SearchResult
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import BrowseMedia, MediaClass, MediaType
from homeassistant.components.sonos.const import MEDIA_TYPE_DIRECTORY, SONOS_TRACKS
from homeassistant.components.sonos.media_browser import (
    build_item_response,
    get_media,
    get_thumbnail_url_full,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import (
    MockMusicServiceItem,
    MockSoCo,
    SoCoMockFactory,
    list_from_json_fixture,
)


def mock_browse_by_idstring(
    search_type: str, idstring: str, start=0, max_items=100, full_album_art_uri=False
) -> list[MockMusicServiceItem]:
    """Mock the call to browse_by_id_string."""
    if search_type == "albums" and idstring in (
        "A:ALBUM/Abbey%20Road",
        "A:ALBUM/Abbey Road",
    ):
        return [
            MockMusicServiceItem(
                "Come Together",
                "S://192.168.42.10/music/The%20Beatles/Abbey%20Road/01%20Come%20Together.mp3",
                "A:ALBUM/Abbey%20Road",
                "object.item.audioItem.musicTrack",
            ),
            MockMusicServiceItem(
                "Something",
                "S://192.168.42.10/music/The%20Beatles/Abbey%20Road/03%20Something.mp3",
                "A:ALBUM/Abbey%20Road",
                "object.item.audioItem.musicTrack",
            ),
        ]
    return None


@pytest.mark.parametrize(
    ("idstring", "expected_type"),
    [
        pytest.param("A:ALBUM/Abbey%20Road", MediaType.ALBUM, id="album"),
        pytest.param(
            "A:ALBUMARTIST/The%20Beatles", MediaType.ARTIST, id="album_artist"
        ),
    ],
)
def test_build_item_response_container_art_uses_media_type(
    idstring: str, expected_type: MediaType
) -> None:
    """Test container art is requested with a MediaType, not a Sonos search type.

    async_get_browse_image matches on MediaType, so requesting the container art
    with the Sonos search type makes the browse image proxy return no image.
    """
    music_library = MagicMock()
    music_library.browse_by_idstring.return_value = [
        MockMusicServiceItem(
            "Come Together",
            "x-file-cifs://192.168.42.10/music/01%20Come%20Together.mp3",
            idstring,
            "object.item.audioItem.musicTrack",
        )
    ]
    music_library.get_music_library_information.return_value = []
    get_thumbnail_url = Mock(return_value="/thumb")

    build_item_response(
        music_library,
        {"search_type": MediaType.ALBUM, "idstring": idstring},
        get_thumbnail_url,
    )

    assert get_thumbnail_url.call_args.args[0] == expected_type


@pytest.mark.parametrize(
    ("idstring", "child_class", "expected_can_play"),
    [
        pytest.param(
            "A:ALBUM/Abbey%20Road",
            "object.item.audioItem.musicTrack",
            True,
            id="single_album",
        ),
        pytest.param(
            "A:ALBUM",
            "object.container.album.musicAlbum",
            False,
            id="album_listing",
        ),
    ],
)
def test_build_item_response_playable_only_for_a_single_album(
    idstring: str, child_class: str, expected_can_play: bool
) -> None:
    """Test a resolved album is playable while the album listing is not.

    can_play is passed a Sonos search type, which for the listing would otherwise
    mark every library listing playable.
    """
    music_library = MagicMock()
    music_library.browse_by_idstring.return_value = [
        MockMusicServiceItem(
            "Abbey Road", "A:ALBUM/Abbey%20Road", idstring, child_class
        )
    ]
    music_library.get_music_library_information.return_value = []

    response = build_item_response(
        music_library,
        {"search_type": MediaType.ALBUM, "idstring": idstring},
        Mock(return_value="/thumb"),
    )

    assert response.can_play is expected_can_play


async def test_build_item_response(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco,
    discover,
) -> None:
    """Test building a browse item response."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    soco_mock.music_library.browse_by_idstring = mock_browse_by_idstring
    browse_item: BrowseMedia = build_item_response(
        soco_mock.music_library,
        {"search_type": MediaType.ALBUM, "idstring": "A:ALBUM/Abbey%20Road"},
        partial(
            get_thumbnail_url_full,
            soco_mock.music_library,
            True,
            None,
        ),
    )
    assert browse_item.title == "Abbey Road"
    assert browse_item.media_class == MediaClass.ALBUM
    assert browse_item.media_content_id == "A:ALBUM/Abbey%20Road"
    assert len(browse_item.children) == 2
    assert browse_item.children[0].media_class == MediaClass.TRACK
    assert browse_item.children[0].title == "Come Together"
    assert (
        browse_item.children[0].media_content_id
        == "x-file-cifs://192.168.42.10/music/The%20Beatles/Abbey%20Road/01%20Come%20Together.mp3"
    )
    assert browse_item.children[1].media_class == MediaClass.TRACK
    assert browse_item.children[1].title == "Something"
    assert (
        browse_item.children[1].media_content_id
        == "x-file-cifs://192.168.42.10/music/The%20Beatles/Abbey%20Road/03%20Something.mp3"
    )


def test_get_media_multisegment_album_id_uses_album_segment() -> None:
    """Test `A:ALBUM/<album>/<artist>` uses album name as lookup search term."""
    music_library = MagicMock()
    music_library.get_music_library_information.return_value = []
    result = get_media(
        music_library,
        "A:ALBUM/Abbey%20Road/The%20Beatles",
        "album",
    )

    assert result is None
    assert music_library.get_music_library_information.call_count == 1
    assert music_library.get_music_library_information.call_args.args == ("albums",)
    assert music_library.get_music_library_information.call_args.kwargs == {
        "search_term": "Abbey Road",
        "full_album_art_uri": True,
    }


def test_get_media_multisegment_album_id_prefers_exact_item_id_match() -> None:
    """Test multi-match disambiguation prefers exact `item_id`."""
    music_library = MagicMock()
    exact_item = MockMusicServiceItem(
        "Abbey Road (Remaster)",
        "A:ALBUM/Abbey%20Road/The%20Beatles",
        "A:ALBUM",
        "object.container.album.musicAlbum",
    )
    music_library.get_music_library_information.return_value = [
        MockMusicServiceItem(
            "Abbey Road",
            "A:ALBUM/Abbey%20Road/Someone%20Else",
            "A:ALBUM",
            "object.container.album.musicAlbum",
        ),
        exact_item,
    ]

    result = get_media(
        music_library,
        "A:ALBUM/Abbey%20Road/The%20Beatles",
        "album",
    )

    assert result is exact_item


def test_get_media_multisegment_album_id_falls_back_to_exact_title_match() -> None:
    """Test multi-match disambiguation falls back to exact title match."""
    music_library = MagicMock()
    title_match_item = MockMusicServiceItem(
        "Abbey Road",
        "A:ALBUM/Abbey%20Road/The%20Beatles%20(Remaster)",
        "A:ALBUM",
        "object.container.album.musicAlbum",
    )
    music_library.get_music_library_information.return_value = [
        MockMusicServiceItem(
            "Abbey Road (Live)",
            "A:ALBUM/Abbey%20Road/The%20Beatles%20(Live)",
            "A:ALBUM",
            "object.container.album.musicAlbum",
        ),
        title_match_item,
    ]

    result = get_media(
        music_library,
        "A:ALBUM/Abbey%20Road/The%20Beatles",
        "album",
    )

    assert result is title_match_item


async def test_browse_media_root(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco,
    discover,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the async_browse_media method."""

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["children"] == snapshot


@pytest.mark.parametrize("sonos_favorites", [SearchResult([], "favorites", 0, 0, 1)])
@pytest.mark.usefixtures("soco")
async def test_browse_media_root_no_favorites(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    music_library: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the root does not show an empty Favorites folder."""
    # Sonos playlists are listed as favorites too
    music_library.get_music_library_information.side_effect = None
    music_library.get_music_library_information.return_value = []
    await async_setup_sonos()

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert "favorites" not in [
        child["media_content_type"] for child in response["result"]["children"]
    ]


@pytest.mark.parametrize(
    ("media_content_type", "media_content_id", "target", "expected_args", "kwargs"),
    [
        pytest.param(
            "music",
            "plex://1/2",
            "homeassistant.components.plex.async_browse_media",
            ("music", "plex://1/2"),
            {"platform": "sonos"},
            id="plex_item",
        ),
        pytest.param(
            "plex",
            "",
            "homeassistant.components.plex.async_browse_media",
            (None, None),
            {"platform": "sonos"},
            id="plex_root",
        ),
        pytest.param(
            "spotify://library",
            "spotify://entry_id",
            "homeassistant.components.spotify.async_browse_media",
            ("spotify://library", "spotify://entry_id"),
            {"can_play_artist": False},
            id="spotify",
        ),
    ],
)
@pytest.mark.usefixtures("soco_factory", "async_autosetup_sonos", "soco")
async def test_browse_media_plex_spotify(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    media_content_type: str,
    media_content_id: str,
    target: str,
    expected_args: tuple[str | None, str | None],
    kwargs: dict[str, str | bool],
) -> None:
    """Test browsing is passed to Plex and Spotify when they are set up."""
    hass.config.components.update({"plex", "spotify"})
    result = BrowseMedia(
        title="Result",
        media_class=MediaClass.DIRECTORY,
        media_content_id="result",
        media_content_type="result",
        can_play=False,
        can_expand=True,
    )

    client = await hass_ws_client()
    with patch(target, return_value=result) as mock_browse:
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/browse_media",
                "entity_id": "media_player.zone_a",
                "media_content_id": media_content_id,
                "media_content_type": media_content_type,
            }
        )
        response = await client.receive_json()

    assert response["success"]
    assert response["result"]["title"] == "Result"
    mock_browse.assert_called_once_with(hass, *expected_args, **kwargs)


@pytest.mark.usefixtures("soco_factory", "async_autosetup_sonos", "soco")
async def test_browse_media_root_spotify(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the root includes Spotify when it is set up."""
    hass.config.components.add("spotify")
    spotify_item = BrowseMedia(
        title="Spotify",
        media_class=MediaClass.APP,
        media_content_id="spotify://entry_id",
        media_content_type="spotify://library",
        can_play=False,
        can_expand=True,
    )
    spotify_root = BrowseMedia(
        title="Spotify",
        media_class=MediaClass.APP,
        media_content_id="spotify://",
        media_content_type="spotify",
        can_play=False,
        can_expand=True,
        children=[spotify_item],
    )

    client = await hass_ws_client()
    with patch(
        "homeassistant.components.spotify.async_browse_media",
        return_value=spotify_root,
    ):
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/browse_media",
                "entity_id": "media_player.zone_a",
            }
        )
        response = await client.receive_json()

    assert response["success"]
    assert "spotify://entry_id" in [
        child["media_content_id"] for child in response["result"]["children"]
    ]


async def test_browse_media_library(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco,
    discover,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the async_browse_media method."""

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_id": "",
            "media_content_type": "library",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["children"] == snapshot


async def test_browse_media_library_albums(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco,
    discover,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the async_browse_media method."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_id": "A:ALBUM",
            "media_content_type": "album",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["children"] == snapshot
    assert soco_mock.music_library.browse_by_idstring.call_count == 1


@pytest.mark.parametrize(
    ("media_content_id", "media_content_type"),
    [
        (
            "",
            "favorites",
        ),
        (
            "object.item.audioItem.audioBook",
            "favorites_folder",
        ),
        (
            "object.container.album.musicAlbum",
            "favorites_folder",
        ),
        (
            "object.container.podcast",
            "favorites_folder",
        ),
    ],
)
async def test_browse_media_favorites(
    async_autosetup_sonos,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
    media_content_id,
    media_content_type,
) -> None:
    """Test the async_browse_media method."""
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_id": media_content_id,
            "media_content_type": media_content_type,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == snapshot


@pytest.mark.parametrize(
    "media_content_id",
    [
        ("S:"),
        ("S://192.168.1.1/music"),
    ],
)
async def test_browse_media_library_folders(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    media_content_id: str,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the async_browse_media method."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_id": media_content_id,
            "media_content_type": MEDIA_TYPE_DIRECTORY,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == snapshot
    assert soco_mock.music_library.browse_by_idstring.call_count == 1


async def test_search_media(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco,
    discover,
    hass_ws_client: WebSocketGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the async_search_media method returns tracks matching the query."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    mock_items = [
        MockMusicServiceItem(
            "Come Together",
            "S://192.168.42.10/music/The%20Beatles/Abbey%20Road/01%20Come%20Together.mp3",
            "A:ALBUM/Abbey%20Road",
            "object.item.audioItem.musicTrack",
            album_art_uri="http://example.com/abbey_road.jpg",
        ),
        MockMusicServiceItem(
            "Something",
            "S://192.168.42.10/music/The%20Beatles/Abbey%20Road/03%20Something.mp3",
            "A:ALBUM/Abbey%20Road",
            "object.item.audioItem.musicTrack",
            album_art_uri="http://example.com/abbey_road.jpg",
        ),
    ]
    soco_mock.music_library.get_music_library_information = Mock(
        return_value=mock_items
    )

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/search_media",
            "entity_id": "media_player.zone_a",
            "search_query": "Come Together",
        }
    )
    response = await client.receive_json()
    assert response["success"]

    assert response["result"] == snapshot

    assert soco_mock.music_library.get_music_library_information.call_args.args == (
        SONOS_TRACKS,
    )
    assert soco_mock.music_library.get_music_library_information.call_args.kwargs == {
        "search_term": "Come Together",
        "full_album_art_uri": True,
        "complete_result": True,
    }


@pytest.mark.parametrize(
    ("media_content_id", "search_type"),
    [
        ("A:ARTIST", "artists"),
        ("A:ALBUMARTIST", "album_artists"),
        ("A:ALBUM", "albums"),
        ("A:GENRE", "genres"),
        ("A:COMPOSER", "composers"),
        ("A:TRACKS", "tracks"),
        ("A:PLAYLISTS", "playlists"),
    ],
)
async def test_search_media_from_library_category(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco,
    discover,
    hass_ws_client: WebSocketGenerator,
    media_content_id: str,
    search_type: str,
) -> None:
    """Test a search from a Music Library category searches that category."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    client = await hass_ws_client()

    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_id": "",
            "media_content_type": "library",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    category = next(
        child
        for child in response["result"]["children"]
        if child["media_content_id"] == media_content_id
    )

    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_id": category["media_content_id"],
            "media_content_type": category["media_content_type"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    page = response["result"]
    assert page["can_search"] is True

    await client.send_json_auto_id(
        {
            "type": "media_player/search_media",
            "entity_id": "media_player.zone_a",
            "media_content_id": page["media_content_id"],
            "media_content_type": page["media_content_type"],
            "search_query": "Abbey",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    soco_mock.music_library.get_music_library_information.assert_called_with(
        search_type,
        search_term="Abbey",
        full_album_art_uri=True,
        complete_result=True,
    )


@pytest.mark.parametrize(
    ("media_content_id", "media_content_type"),
    [
        pytest.param("A:ALBUMARTIST/Beatles", MediaType.ARTIST, id="artist"),
        pytest.param("S:", MEDIA_TYPE_DIRECTORY, id="folders"),
        pytest.param("S://192.168.1.1/music", MEDIA_TYPE_DIRECTORY, id="share"),
    ],
)
async def test_browse_media_not_searchable(
    hass: HomeAssistant,
    async_autosetup_sonos,
    soco,
    discover,
    hass_ws_client: WebSocketGenerator,
    media_content_id: str,
    media_content_type: str,
) -> None:
    """Test library pages below the categories and folders are not searchable."""
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_id": media_content_id,
            "media_content_type": media_content_type,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["can_search"] is False


async def test_search_media_invalid_media_content_type(
    hass: HomeAssistant,
    async_autosetup_sonos,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that async_search_media raises on an unsupported media_content_type."""
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/search_media",
            "entity_id": "media_player.zone_a",
            "media_content_type": "movie",
            "media_content_id": "some_id",
            "search_query": "test",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "home_assistant_error"
    assert response["error"]["translation_key"] == "invalid_media_content_type"
    assert response["error"]["translation_placeholders"] == {
        "media_content_type": "movie"
    }


@pytest.mark.parametrize(
    ("media_content_type", "media_content_id"),
    [
        pytest.param(
            MediaType.TRACK,
            "x-sonos-spotify:spotify%3atrack%3a5bcTCx?sid=12&flags=8224&sn=3",
            id="music_service_track",
        ),
        pytest.param(
            MediaType.TRACK,
            "x-file-cifs://server/Music/Abbey%20Road/01%20-%20Come%20Together.mp3",
            id="local_library_track",
        ),
        pytest.param(
            MediaType.ALBUM,
            "A:ALBUM/Abbey%20Road",
            id="album",
        ),
    ],
)
@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_browse_image_url_round_trip(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_content_type: str,
    media_content_id: str,
) -> None:
    """Test the browse thumbnail URL hands the exact content id back to the proxy."""
    entity_comp = hass.data["entity_components"]["media_player"]
    player = entity_comp.get_entity("media_player.zone_a")
    url = get_thumbnail_url_full(
        player.media,
        False,
        player.get_browse_image_url,
        media_content_type,
        media_content_id,
    )

    client = await hass_client()
    with patch.object(
        player, "async_get_browse_image", return_value=(b"image", "image/jpeg")
    ) as mock_get_browse_image:
        resp = await client.get(url)

    assert resp.status == HTTPStatus.OK
    mock_get_browse_image.assert_awaited_once_with(
        media_content_type, media_content_id, None
    )


@pytest.mark.parametrize(
    ("track_uri", "expected_query"),
    [
        pytest.param(
            "x-sonos-spotify:spotify%3atrack%3a5bcTCx?sid=12&flags=8224&sn=3",
            "s=1&u=x-sonos-spotify%3Aspotify%253atrack%253a5bcTCx%3Fsid%3D12"
            "%26flags%3D8224%26sn%3D3",
            id="music_service",
        ),
        pytest.param(
            "x-sonosapi-hls-static:track-%3esoundcloud%3atracks%3a1610992905"
            "?sid=160&flags=8232&sn=25",
            "s=1&u=x-sonosapi-hls-static%3Atrack-%253esoundcloud%253atracks"
            "%253a1610992905%3Fsid%3D160%26flags%3D8232%26sn%3D25",
            id="soundcloud",
        ),
        pytest.param(
            "x-file-cifs://server/Music/Abbey%20Road/01%20-%20Come%20Together.mp3",
            "u=x-file-cifs%3A%2F%2Fserver%2FMusic%2FAbbey%2520Road%2F01%2520-"
            "%2520Come%2520Together.mp3",
            id="local_library",
        ),
    ],
)
@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_browse_image_for_track(
    hass: HomeAssistant,
    track_uri: str,
    expected_query: str,
) -> None:
    """Test a track's browse image is fetched from the art URL built from its URI."""
    entity_comp = hass.data["entity_components"]["media_player"]
    player = entity_comp.get_entity("media_player.zone_a")
    player.media.library.build_album_art_full_uri = Mock(
        side_effect=lambda path: f"http://192.168.42.2:1400{path}"
    )

    with patch.object(
        player, "_async_fetch_image", return_value=(b"image", "image/jpeg")
    ) as mock_fetch:
        result = await player.async_get_browse_image(MediaType.TRACK, track_uri)

    assert result == (b"image", "image/jpeg")
    mock_fetch.assert_awaited_once_with(
        f"http://192.168.42.2:1400/getaa?{expected_query}"
    )


@pytest.mark.usefixtures("async_autosetup_sonos")
@pytest.mark.parametrize(
    "media_type",
    [pytest.param("movie", id="unsupported"), pytest.param("album", id="missing")],
)
async def test_browse_missing_media(
    hass_ws_client: WebSocketGenerator, soco: MockSoCo, media_type: str
) -> None:
    """Report a missing item with the original browser request."""
    soco.music_library.browse_by_idstring.side_effect = None
    soco.music_library.browse_by_idstring.return_value = None
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_type": media_type,
            "media_content_id": "A:ALBUM/Missing",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert (
        response["error"]["message"]
        == f"Media not found: {media_type} / A:ALBUM/Missing"
    )


@pytest.mark.usefixtures("async_autosetup_sonos")
@pytest.mark.parametrize(
    "category", ["A:GENRE/Classic%20Rock", "A:COMPOSER/John%20Lennon"]
)
async def test_browse_album_from_category(
    hass_ws_client: WebSocketGenerator,
    soco: MockSoCo,
    category: str,
    sonos_queue: list[DidlMusicTrack],
) -> None:
    """Browse an album via its album artist after navigating a category."""
    tracks = [
        track for track in sonos_queue if getattr(track, "album", None) == "Abbey Road"
    ]
    browse = soco.music_library.browse_by_idstring
    albums = list_from_json_fixture("music_library_albums.json")
    browse.side_effect = lambda search_type, idstring, **kwargs: {
        "A:ALBUMARTIST/Beatles/Abbey Road": tracks,
        "A:ALBUMARTIST/Beatles": albums,
    }[idstring]
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_type": "album",
            "media_content_id": f"{category}/Beatles/Abbey%20Road",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["title"] == "Abbey Road"
    assert [item["title"] for item in response["result"]["children"]] == [
        track.title for track in tracks
    ]
    assert browse.call_args_list[0].args == (
        "albums",
        "A:ALBUMARTIST/Beatles/Abbey Road",
    )


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_browse_local_audio(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, tmp_path: Path
) -> None:
    """Offer local audio and exclude video files from the Sonos browser."""
    hass.config.media_dirs = {"local": str(tmp_path)}
    for filename in ("track.mp3", "video.mp4"):
        await hass.async_add_executor_job((tmp_path / filename).touch)
    assert await async_setup_component(hass, "media_source", {})
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    local = next(
        child
        for child in response["result"]["children"]
        if child["media_content_id"].startswith("media-source://media_source")
    )
    await client.send_json(
        {
            "id": 2,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
            "media_content_type": local["media_content_type"],
            "media_content_id": local["media_content_id"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert [child["title"] for child in response["result"]["children"]] == ["track.mp3"]


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_browse_root_plex(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Offer Plex in the browser when configured."""
    hass.config.components.add("plex")
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.zone_a",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert any(
        child["media_content_type"] == "plex"
        for child in response["result"]["children"]
    )
