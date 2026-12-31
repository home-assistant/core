"""Test Music Assistant media browser implementation."""

from unittest.mock import AsyncMock, MagicMock, patch

from music_assistant_client.helpers import LinkedUser
from music_assistant_models.auth import AuthProviderType
from music_assistant_models.enums import MediaType as MASSMediaType
from music_assistant_models.errors import MediaNotFoundError
from music_assistant_models.media_items import (
    AudioSource,
    BrowseFolder,
    Playlist,
    ProviderMapping,
    SearchResults,
    Track,
)
import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
    SearchError,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.music_assistant.const import DOMAIN
from homeassistant.components.music_assistant.media_browser import (
    LIBRARY_ALBUMS,
    LIBRARY_ARTISTS,
    LIBRARY_AUDIOBOOKS,
    LIBRARY_PLAYLISTS,
    LIBRARY_PODCASTS,
    LIBRARY_RADIO,
    LIBRARY_TRACKS,
    MEDIA_TYPE_AUDIOBOOK,
    MEDIA_TYPE_FOLDER,
    MEDIA_TYPE_RADIO,
    async_browse_media,
    async_search_media,
)
from homeassistant.const import TargetKey
from homeassistant.core import Context, HomeAssistant

from .common import setup_integration_from_fixtures


@pytest.mark.parametrize(
    ("media_content_id", "media_content_type", "expected"),
    [
        (LIBRARY_PLAYLISTS, MediaType.PLAYLIST, "library://playlist/40"),
        (LIBRARY_ARTISTS, MediaType.ARTIST, "library://artist/127"),
        (LIBRARY_ALBUMS, MediaType.ALBUM, "library://album/396"),
        (LIBRARY_TRACKS, MediaType.TRACK, "library://track/456"),
        (LIBRARY_RADIO, DOMAIN, "library://radio/1"),
        (LIBRARY_PODCASTS, MediaType.PODCAST, "library://podcast/6"),
        (LIBRARY_AUDIOBOOKS, DOMAIN, "library://audiobook/1"),
        ("library://artist/127", MediaType.ARTIST, "library://album/115"),
        ("library://album/396", MediaType.ALBUM, "library://track/247"),
        ("library://playlist/40", DOMAIN, "tidal--Ah76MuMg://track/77616130"),
        (None, None, "artists"),
    ],
)
async def test_browse_media_root(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_id: str,
    media_content_type: str,
    expected: str,
) -> None:
    """Test the async_browse_media method."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    state = hass.states.get(entity_id)
    assert state
    browse_item: BrowseMedia = await async_browse_media(
        hass, music_assistant_client, media_content_id, media_content_type
    )
    assert browse_item.children[0].media_content_id == expected


async def test_browse_media_not_found(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test the async_browse_media method when media is not found."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "media_player.test_player_1"
    state = hass.states.get(entity_id)
    assert state

    with pytest.raises(BrowseError, match="Media not found: unknown / unknown"):
        await async_browse_media(hass, music_assistant_client, "unknown", "unknown")


class MockSearchResults:
    """Mock search results."""

    def __init__(self, media_types: list[str]) -> None:
        """Initialize mock search results."""
        self.artists = []
        self.albums = []
        self.tracks = []
        self.playlists = []
        self.radio = []
        self.podcasts = []
        self.audiobooks = []

        # Create mock items based on requested media types
        for media_type in media_types:
            items = []
            for i in range(5):  # Create 5 mock items for each type
                item = MagicMock()
                item.name = f"Test {media_type} {i}"
                item.uri = f"library://{media_type}/{i}"
                item.available = True
                item.artists = []
                media_type_mock = MagicMock()
                media_type_mock.value = media_type
                item.media_type = media_type_mock
                items.append(item)

            # Assign to the appropriate attribute
            if media_type == "artist":
                self.artists = items
            elif media_type == "album":
                self.albums = items
            elif media_type == "track":
                self.tracks = items
            elif media_type == "playlist":
                self.playlists = items
            elif media_type == "radio":
                self.radio = items
            elif media_type == "podcast":
                self.podcasts = items
            elif media_type == "audiobook":
                self.audiobooks = items


@pytest.mark.parametrize(
    ("search_query", "media_content_type", "expected_items"),
    [
        # Search for tracks
        ("track", MediaType.TRACK, 5),
        # Search for albums
        ("album", MediaType.ALBUM, 5),
        # Search for artists
        ("artist", MediaType.ARTIST, 5),
        # Search for playlists
        ("playlist", MediaType.PLAYLIST, 5),
        # Search for radio stations
        ("radio", MEDIA_TYPE_RADIO, 5),
        # Search for podcasts
        ("podcast", MediaType.PODCAST, 5),
        # Search for audiobooks
        ("audiobook", MEDIA_TYPE_AUDIOBOOK, 5),
        # Search with no media type specified (should return all types)
        ("music", None, 35),
    ],
)
async def test_search_media(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    search_query: str,
    media_content_type: str,
    expected_items: int,
) -> None:
    """Test the async_search_media method with different content types."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    # Create mock search results
    media_types = []
    if media_content_type == MediaType.TRACK:
        media_types = ["track"]
    elif media_content_type == MediaType.ALBUM:
        media_types = ["album"]
    elif media_content_type == MediaType.ARTIST:
        media_types = ["artist"]
    elif media_content_type == MediaType.PLAYLIST:
        media_types = ["playlist"]
    elif media_content_type == MEDIA_TYPE_RADIO:
        media_types = ["radio"]
    elif media_content_type == MediaType.PODCAST:
        media_types = ["podcast"]
    elif media_content_type == MEDIA_TYPE_AUDIOBOOK:
        media_types = ["audiobook"]
    elif media_content_type is None:
        media_types = [
            "artist",
            "album",
            "track",
            "playlist",
            "radio",
            "podcast",
            "audiobook",
        ]

    mock_results = MockSearchResults(media_types)

    # Use patch instead of trying to mock return_value
    with patch.object(
        music_assistant_client.music, "search", return_value=mock_results
    ):
        # Create search query
        query = SearchMediaQuery(
            search_query=search_query,
            media_content_type=media_content_type,
        )

        # Perform search
        search_results = await async_search_media(music_assistant_client, query)

        # Verify search results
        assert isinstance(search_results, SearchMedia)

        if media_content_type is not None:
            # For specific media types, expect up to 5 results
            assert len(search_results.result) <= 5
        else:
            # For "all types" search, we'd expect items from each type
            # But since we're returning exactly 5 items per type (from mock)
            # we'd expect 5 * 7 = 35 items maximum
            assert len(search_results.result) <= 35


@pytest.mark.parametrize(
    ("search_query", "media_filter_classes", "expected_media_types"),
    [
        # Search for tracks
        ("track", {MediaClass.TRACK}, ["track"]),
        # Search for albums
        ("album", {MediaClass.ALBUM}, ["album"]),
        # Search for artists
        ("artist", {MediaClass.ARTIST}, ["artist"]),
        # Search for playlists
        ("playlist", {MediaClass.PLAYLIST}, ["playlist"]),
        # Search for multiple media classes
        ("music", {MediaClass.ALBUM, MediaClass.TRACK}, ["album", "track"]),
    ],
)
async def test_search_media_with_filter_classes(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    search_query: str,
    media_filter_classes: set[MediaClass],
    expected_media_types: list[str],
) -> None:
    """Test the async_search_media method with different media filter classes."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    # Create mock search results
    mock_results = MockSearchResults(expected_media_types)

    # Use patch instead of trying to mock return_value directly
    with patch.object(
        music_assistant_client.music, "search", return_value=mock_results
    ):
        # Create search query
        query = SearchMediaQuery(
            search_query=search_query,
            media_filter_classes=media_filter_classes,
        )

        # Perform search
        search_results = await async_search_media(music_assistant_client, query)

        # Verify search results
        assert isinstance(search_results, SearchMedia)
        expected_items = len(expected_media_types) * 5  # 5 items per media type
        assert len(search_results.result) <= expected_items


async def test_search_media_within_album(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test searching within an album context."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    # Mock album and tracks
    album = MagicMock()
    album.item_id = "396"
    album.provider = "library"

    tracks = []
    for i in range(5):
        track = MagicMock()
        track.name = f"Test Track {i}"
        track.uri = f"library://track/{i}"
        track.available = True
        track.artists = []
        media_type_mock = MagicMock()
        media_type_mock.value = "track"
        track.media_type = media_type_mock
        tracks.append(track)

    # Set up mocks using patch
    with (
        patch.object(
            music_assistant_client.music, "get_item_by_uri", return_value=album
        ),
        patch.object(
            music_assistant_client.music, "get_album_tracks", return_value=tracks
        ),
    ):
        # Create search query within an album
        album_uri = "library://album/396"
        query = SearchMediaQuery(
            search_query="track",
            media_content_id=album_uri,
        )

        # Perform search
        search_results = await async_search_media(music_assistant_client, query)

        # Verify search results
        assert isinstance(search_results, SearchMedia)
        assert len(search_results.result) > 0  # Should have results


async def test_search_media_within_playlist(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test searching within a playlist context."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    playlist = MagicMock()
    playlist.item_id = "40"
    playlist.provider = "library"

    with (
        patch.object(
            music_assistant_client.music, "get_item_by_uri", return_value=playlist
        ),
        patch.object(music_assistant_client.music, "search") as mock_search,
    ):
        query = SearchMediaQuery(
            search_query="fooled",
            media_content_id="library://playlist/40",
        )
        search_results = await async_search_media(music_assistant_client, query)

    # the playlist tracks are filtered locally, without hitting the search api
    mock_search.assert_not_called()
    assert [item.title for item in search_results.result] == [
        "The Who - Won't Get Fooled Again"
    ]


@pytest.mark.parametrize(
    ("media_content_id", "expected_media_type"),
    [
        (LIBRARY_ARTISTS, MASSMediaType.ARTIST),
        (LIBRARY_ALBUMS, MASSMediaType.ALBUM),
        (LIBRARY_TRACKS, MASSMediaType.TRACK),
        (LIBRARY_PLAYLISTS, MASSMediaType.PLAYLIST),
        (LIBRARY_RADIO, MASSMediaType.RADIO),
        (LIBRARY_PODCASTS, MASSMediaType.PODCAST),
        (LIBRARY_AUDIOBOOKS, MASSMediaType.AUDIOBOOK),
    ],
)
async def test_search_media_scoped_to_library(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_id: str,
    expected_media_type: MASSMediaType,
) -> None:
    """Test that searching from a library listing only searches that library.

    The browse tree reports the library listings as our own domain instead of a
    concrete media type, so the listing id is what scopes the search.
    """
    await setup_integration_from_fixtures(hass, music_assistant_client)

    mock_results = MockSearchResults([expected_media_type.value])

    with patch.object(
        music_assistant_client.music, "search", return_value=mock_results
    ) as mock_search:
        query = SearchMediaQuery(
            search_query="test",
            media_content_type=DOMAIN,
            media_content_id=media_content_id,
        )
        search_results = await async_search_media(music_assistant_client, query)

    assert mock_search.call_args.kwargs["media_types"] == [expected_media_type]
    assert len(search_results.result) == 5


@pytest.mark.parametrize(
    ("media_content_id", "media_content_type"),
    [
        (LIBRARY_ARTISTS, MediaType.ARTIST),
        (LIBRARY_ALBUMS, MediaType.ALBUM),
        (LIBRARY_TRACKS, MediaType.TRACK),
        (LIBRARY_PLAYLISTS, MediaType.PLAYLIST),
        (LIBRARY_RADIO, DOMAIN),
        (LIBRARY_PODCASTS, MediaType.PODCAST),
        (LIBRARY_AUDIOBOOKS, DOMAIN),
        ("library://artist/127", MediaType.ARTIST),
        ("library://album/396", MediaType.ALBUM),
        ("library://playlist/40", DOMAIN),
    ],
)
async def test_browse_media_can_search(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_id: str,
    media_content_type: str,
) -> None:
    """Test that browse listings tell the media browser they can be searched."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    browse_item = await async_browse_media(
        hass, music_assistant_client, media_content_id, media_content_type
    )

    assert browse_item.can_search is True


async def test_search_media_websocket_from_root(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that searching from the root only searches Music Assistant."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    root = await async_browse_media(hass, music_assistant_client, None, None)
    assert root.can_search is True

    client = await hass_ws_client(hass)
    with (
        patch.object(
            music_assistant_client.music,
            "search",
            return_value=MockSearchResults(["track"]),
        ) as mock_search,
        patch(
            "homeassistant.components.media_source.async_search_media"
        ) as mock_media_source_search,
    ):
        # the media browser leaves out the content id and type at the root
        await client.send_json_auto_id(
            {
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player_1",
                "search_query": "test",
            }
        )
        msg = await client.receive_json()

    assert msg["success"]
    mock_media_source_search.assert_not_called()
    assert mock_search.call_args.kwargs["media_types"] == [
        MASSMediaType.ARTIST,
        MASSMediaType.ALBUM,
        MASSMediaType.TRACK,
        MASSMediaType.PLAYLIST,
        MASSMediaType.RADIO,
        MASSMediaType.AUDIOBOOK,
        MASSMediaType.PODCAST,
    ]
    assert len(msg["result"]["result"]) == 5
    assert all(
        not item["media_content_id"].startswith("media-source://")
        for item in msg["result"]["result"]
    )


async def test_browse_artist_search_media_classes(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that an artist listing offers its searchable media classes."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    browse_item = await async_browse_media(
        hass, music_assistant_client, "library://artist/127", MediaType.ARTIST
    )

    assert browse_item.search_media_classes == [MediaClass.ALBUM, MediaClass.TRACK]


@pytest.mark.parametrize(
    "media_content_type",
    [MediaType.MUSIC, MediaType.ARTIST, None],
)
async def test_search_within_artist_ignores_surrounding_media_type(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_type: str | None,
) -> None:
    """Test that an artist search returns its albums and tracks either way.

    An artist holds no artists, so a surrounding artist media type must not be
    taken as the thing to look for, or the whole response gets discarded.
    """
    await setup_integration_from_fixtures(hass, music_assistant_client)

    artist = MagicMock()
    artist.name = "Test Artist"
    mock = MockSearchResults(["album", "track"])

    with (
        patch.object(
            music_assistant_client.music, "get_item_by_uri", return_value=artist
        ),
        patch.object(
            music_assistant_client.music,
            "search",
            return_value=SearchResults(albums=mock.albums, tracks=mock.tracks),
        ) as mock_search,
    ):
        search_results = await async_search_media(
            music_assistant_client,
            SearchMediaQuery(
                search_query="test",
                media_content_type=media_content_type,
                media_content_id="library://artist/127",
            ),
        )

    assert mock_search.call_args.kwargs["media_types"] == [
        MASSMediaType.ALBUM,
        MASSMediaType.TRACK,
    ]
    assert {item.media_class for item in search_results.result} == {
        MediaClass.ALBUM,
        MediaClass.TRACK,
    }


@pytest.mark.parametrize(
    "media_content_type",
    [MediaType.MUSIC, MediaType.ARTIST],
)
@pytest.mark.parametrize(
    ("media_filter_classes", "expected_media_types", "expected_classes"),
    [
        (
            None,
            [MASSMediaType.ALBUM, MASSMediaType.TRACK],
            {MediaClass.ALBUM, MediaClass.TRACK},
        ),
        ({MediaClass.ALBUM}, [MASSMediaType.ALBUM], {MediaClass.ALBUM}),
        ({MediaClass.TRACK}, [MASSMediaType.TRACK], {MediaClass.TRACK}),
    ],
)
async def test_search_within_artist_with_filter_classes(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_type: str,
    media_filter_classes: set[MediaClass] | None,
    expected_media_types: list[MASSMediaType],
    expected_classes: set[MediaClass],
) -> None:
    """Test that the filters offered on an artist listing narrow its results.

    A filter is picked by the user, so it has to win from whatever media type
    happens to surround the search.
    """
    await setup_integration_from_fixtures(hass, music_assistant_client)

    artist = MagicMock()
    artist.name = "Test Artist"
    mock = MockSearchResults(["album", "track"])

    with (
        patch.object(
            music_assistant_client.music, "get_item_by_uri", return_value=artist
        ),
        patch.object(
            music_assistant_client.music,
            "search",
            return_value=SearchResults(albums=mock.albums, tracks=mock.tracks),
        ) as mock_search,
    ):
        search_results = await async_search_media(
            music_assistant_client,
            SearchMediaQuery(
                search_query="test",
                media_content_type=media_content_type,
                media_content_id="library://artist/127",
                media_filter_classes=media_filter_classes,
            ),
        )

    # the artist name scopes the query that is sent to the search api
    assert mock_search.call_args.args[0] == "Test Artist - test"
    # a filter narrows what we ask for, instead of asking for everything
    # an artist can hold and dropping most of the response again
    assert mock_search.call_args.kwargs["media_types"] == expected_media_types
    assert {item.media_class for item in search_results.result} == expected_classes


@pytest.mark.parametrize(
    ("media_content_id", "expected_media_types"),
    [
        (
            None,
            [
                MASSMediaType.ARTIST,
                MASSMediaType.ALBUM,
                MASSMediaType.TRACK,
                MASSMediaType.PLAYLIST,
            ],
        ),
        # inside an artist there is no more music to be had than their own
        ("library://artist/127", [MASSMediaType.ALBUM, MASSMediaType.TRACK]),
    ],
)
async def test_search_media_music_class_searches_music(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_id: str | None,
    expected_media_types: list[MASSMediaType],
) -> None:
    """Test that asking for music searches music instead of radio.

    A voice assistant sends this class for a plain "play something" request,
    and we hand radio stations back to HA under the same class, which is why
    it used to end up searching radio only.
    """
    await setup_integration_from_fixtures(hass, music_assistant_client)

    artist = MagicMock()
    artist.name = "Test Artist"
    mock = MockSearchResults(["artist", "album", "track", "playlist"])

    with (
        patch.object(
            music_assistant_client.music, "get_item_by_uri", return_value=artist
        ),
        patch.object(
            music_assistant_client.music,
            "search",
            return_value=SearchResults(
                artists=mock.artists,
                albums=mock.albums,
                tracks=mock.tracks,
                playlists=mock.playlists,
            ),
        ) as mock_search,
    ):
        search_results = await async_search_media(
            music_assistant_client,
            SearchMediaQuery(
                search_query="some artist",
                media_content_id=media_content_id,
                media_filter_classes={MediaClass.MUSIC},
            ),
        )

    assert mock_search.call_args.kwargs["media_types"] == expected_media_types
    assert search_results.result


async def test_search_media_channel_class_searches_radio(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that filtering by channel searches radio stations."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    mock = MockSearchResults(["radio"])

    with patch.object(
        music_assistant_client.music,
        "search",
        return_value=SearchResults(radio=mock.radio),
    ) as mock_search:
        search_results = await async_search_media(
            music_assistant_client,
            SearchMediaQuery(
                search_query="HR-Info",
                media_filter_classes={MediaClass.CHANNEL},
            ),
        )

    assert mock_search.call_args.kwargs["media_types"] == [MASSMediaType.RADIO]
    assert [item.media_content_id for item in search_results.result] == [
        f"library://radio/{i}" for i in range(5)
    ]


@pytest.mark.parametrize(
    ("media_content_id", "media_filter_classes"),
    [
        # an artist holds no playlists or radio stations, so there is nothing to find
        ("library://artist/127", {MediaClass.PLAYLIST}),
        ("library://artist/127", {MediaClass.CHANNEL}),
        # nothing we can search for is an image
        ("library://artist/127", {MediaClass.IMAGE}),
        (None, {MediaClass.IMAGE}),
    ],
)
async def test_search_media_with_unsearchable_filter(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_id: str | None,
    media_filter_classes: set[MediaClass],
) -> None:
    """Test that a filter we cannot honour returns nothing, not everything."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    with patch.object(music_assistant_client.music, "search") as mock_search:
        search_results = await async_search_media(
            music_assistant_client,
            SearchMediaQuery(
                search_query="test",
                media_content_id=media_content_id,
                media_filter_classes=media_filter_classes,
            ),
        )

    mock_search.assert_not_called()
    assert search_results.result == []


async def test_search_media_results_are_browsable(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that every expandable search result can actually be browsed."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    media_types = ["artist", "album", "track", "playlist", "radio", "podcast"]
    mock = MockSearchResults(media_types)
    results = SearchResults(
        artists=mock.artists,
        albums=mock.albums,
        tracks=mock.tracks,
        playlists=mock.playlists,
        radio=mock.radio,
        podcasts=mock.podcasts,
    )

    with patch.object(music_assistant_client.music, "search", return_value=results):
        search_results = await async_search_media(
            music_assistant_client, SearchMediaQuery(search_query="test")
        )

    expandable = [item for item in search_results.result if item.can_expand]
    assert expandable
    for item in expandable:
        # raises BrowseError if the browse tree has no route for this item
        await async_browse_media(
            hass, music_assistant_client, item.media_content_id, item.media_content_type
        )


async def test_search_media_results_can_search(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that only artist, album and playlist results can be searched inside."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    mock = MockSearchResults(
        ["artist", "album", "track", "playlist", "radio", "podcast", "audiobook"]
    )
    for items in (
        mock.artists,
        mock.albums,
        mock.tracks,
        mock.playlists,
        mock.radio,
        mock.podcasts,
        mock.audiobooks,
    ):
        for item in items:
            # The search inside check needs the real media type.
            item.media_type = MASSMediaType(item.media_type.value)

    with patch.object(music_assistant_client.music, "search", return_value=mock):
        search_results = await async_search_media(
            music_assistant_client, SearchMediaQuery(search_query="test")
        )

    assert len(search_results.result) == 35
    assert {
        item.media_content_id for item in search_results.result if item.can_search
    } == {
        f"library://{media_type}/{index}"
        for media_type in ("artist", "album", "playlist")
        for index in range(5)
    }


async def test_search_media_websocket_from_library_listing(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test searching a library listing the way the media browser does.

    The media browser reports the listing as the child that its parent built, so
    it sends our domain as the content type and the listing id as the content id.
    """
    await setup_integration_from_fixtures(hass, music_assistant_client)

    root = await async_browse_media(hass, music_assistant_client, None, None)
    artists_child = next(
        child for child in root.children if child.media_content_id == LIBRARY_ARTISTS
    )
    listing = await async_browse_media(
        hass,
        music_assistant_client,
        artists_child.media_content_id,
        artists_child.media_content_type,
    )
    assert listing.can_search is True

    client = await hass_ws_client(hass)
    with patch.object(
        music_assistant_client.music,
        "search",
        return_value=MockSearchResults(["artist"]),
    ) as mock_search:
        await client.send_json_auto_id(
            {
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player_1",
                "search_query": "test",
                "media_content_id": artists_child.media_content_id,
                "media_content_type": artists_child.media_content_type,
            }
        )
        msg = await client.receive_json()

    assert msg["success"]
    assert mock_search.call_args.kwargs["media_types"] == [MASSMediaType.ARTIST]
    assert len(msg["result"]["result"]) == 5
    assert all(item["media_class"] == "artist" for item in msg["result"]["result"])


async def test_search_media_error(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that search errors are properly handled."""
    await setup_integration_from_fixtures(hass, music_assistant_client)

    # Use patch to cause an exception
    with patch.object(
        music_assistant_client.music, "search", side_effect=Exception("Search failed")
    ):
        # Create search query
        query = SearchMediaQuery(
            search_query="error test",
        )

        # Verify that the error is caught and a SearchError is raised
        with pytest.raises(SearchError, match="Error searching for error test"):
            await async_search_media(music_assistant_client, query)


def _mapping(item_id: str, provider: str, available: bool = True) -> set:
    """Return the provider mappings of an item the server sends."""
    return {
        ProviderMapping(
            item_id=item_id,
            provider_domain=provider,
            provider_instance=provider,
            available=available,
        )
    }


SPOTIFY_ROOT = BrowseFolder(
    item_id="root",
    provider="spotify",
    path="spotify://",
    uri="spotify://",
    name="Spotify",
)
BUILTIN_ROOT = BrowseFolder(
    item_id="root",
    provider="builtin",
    path="builtin://",
    uri="builtin://",
    name="Music Assistant",
)
LIVE_SOURCES_ROOT = BrowseFolder(
    item_id="root",
    provider="live_sources",
    path="live_sources://",
    uri="live_sources://",
    name="Live sources",
)


async def test_browse_root_lists_the_browse_tree(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """The root lists the browse tree of the server after the library folders."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.music.browse = AsyncMock(
        return_value=[BUILTIN_ROOT, SPOTIFY_ROOT, LIVE_SOURCES_ROOT]
    )
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.test_player_1",
        }
    )
    response = await client.receive_json()
    assert response["success"]

    children = response["result"]["children"]
    # the library folders already list the items of the builtin provider
    assert "Music Assistant" not in [child["title"] for child in children]
    assert [child["title"] for child in children][7:9] == ["Spotify", "Live sources"]
    assert children[8] == {
        "title": "Live sources",
        "media_class": MediaClass.DIRECTORY,
        "media_content_type": MEDIA_TYPE_FOLDER,
        "media_content_id": '["live_sources://","Live sources"]',
        "children_media_class": None,
        "can_play": False,
        "can_expand": True,
        "can_search": False,
        "search_media_classes": None,
        "thumbnail": "/api/brands/integration/music_assistant/logo.png",
    }
    # the live sources are the ones this player can play
    music_assistant_client.music.browse.assert_awaited_once()
    assert (
        music_assistant_client.music.browse.call_args.kwargs["player_id"]
        == "00:00:00:00:00:01"
    )


async def test_browse_folder(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """A folder lists its subfolders and its playable items."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.music.browse = AsyncMock(
        return_value=[
            BrowseFolder(item_id="back", provider="spotify", path="root", name=".."),
            BrowseFolder(
                item_id="new-releases",
                provider="spotify",
                path="spotify://new-releases",
                name="New Releases",
            ),
            AudioSource(
                item_id="line_in",
                provider="sendspin",
                name="Record player",
                provider_mappings=_mapping("line_in", "sendspin"),
            ),
            Track(
                item_id="1",
                provider="spotify",
                name="Track 1",
                provider_mappings=_mapping("1", "spotify"),
            ),
            Track(
                item_id="2",
                provider="spotify",
                name="Track 2",
                provider_mappings=_mapping("2", "spotify", available=False),
            ),
        ]
    )

    result = await async_browse_media(
        hass,
        music_assistant_client,
        '["spotify://","Spotify"]',
        MEDIA_TYPE_FOLDER,
        "00:00:00:00:00:01",
    )

    music_assistant_client.music.browse.assert_awaited_once_with(
        "spotify://", player_id="00:00:00:00:00:01", user=None
    )
    assert result.title == "Spotify"
    assert result.media_content_id == '["spotify://","Spotify"]'
    assert [
        (
            child.title,
            child.media_class,
            child.media_content_type,
            child.media_content_id,
            child.can_play,
            child.can_expand,
        )
        for child in result.children
    ] == [
        (
            "New Releases",
            MediaClass.DIRECTORY,
            MEDIA_TYPE_FOLDER,
            '["spotify://new-releases","New Releases"]',
            False,
            True,
        ),
        (
            "Record player",
            MediaClass.MUSIC,
            MediaType.MUSIC,
            "sendspin://audio_source/line_in",
            True,
            False,
        ),
        (
            "Track 1",
            MediaClass.TRACK,
            MediaType.MUSIC,
            "spotify://track/1",
            True,
            False,
        ),
    ]


@pytest.mark.parametrize(
    "media_content_id",
    ["spotify://", '["spotify://"]', '[42,"Spotify"]', '"ab"'],
)
async def test_browse_folder_with_an_invalid_id(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_id: str,
) -> None:
    """A folder id that does not hold a path and a name is not found."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    with pytest.raises(BrowseError, match="Media not found"):
        await async_browse_media(
            hass, music_assistant_client, media_content_id, MEDIA_TYPE_FOLDER
        )


@pytest.mark.parametrize(
    ("user_id", "expected_user"),
    [
        pytest.param(
            "c7a700ca85784a458e210da573fab731",
            LinkedUser(
                provider=AuthProviderType.HOME_ASSISTANT,
                user_id="c7a700ca85784a458e210da573fab731",
                required=False,
            ),
            id="calling user",
        ),
        pytest.param(None, None, id="no calling user"),
    ],
)
async def test_browse_folder_acts_as_calling_user(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    user_id: str | None,
    expected_user: LinkedUser | None,
) -> None:
    """A folder lists the music sources of the user that browses it."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    MockUser(id="c7a700ca85784a458e210da573fab731", is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.BROWSE_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player_1",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: '["spotify://","Spotify"]',
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MEDIA_TYPE_FOLDER,
        },
        blocking=True,
        return_response=True,
        context=Context(user_id=user_id),
    )

    assert music_assistant_client.music.browse.call_args.kwargs["user"] == expected_user


@pytest.mark.parametrize(
    ("media_content_id", "listing"),
    [
        ("library://artist/127", "get_artist_albums"),
        ("library://album/396", "get_album_tracks"),
        ("library://playlist/40", "get_playlist_tracks"),
    ],
)
async def test_expand_item_acts_as_calling_user(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_id: str,
    listing: str,
) -> None:
    """An artist, album or playlist opens as the user that browses it."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    MockUser(id="c7a700ca85784a458e210da573fab731", is_owner=True).add_to_hass(hass)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.BROWSE_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player_1",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_content_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
        },
        blocking=True,
        return_response=True,
        context=Context(user_id="c7a700ca85784a458e210da573fab731"),
    )

    expected_user = LinkedUser(
        provider=AuthProviderType.HOME_ASSISTANT,
        user_id="c7a700ca85784a458e210da573fab731",
        required=False,
    )
    music = music_assistant_client.music
    assert music.get_item_by_uri.call_args.kwargs["user"] == expected_user
    assert getattr(music, listing).call_args.kwargs["user"] == expected_user


@pytest.mark.parametrize(
    ("media_content_id", "listing"),
    [
        ("library://album/396", "get_album_tracks"),
        ("library://playlist/40", "get_playlist_tracks"),
        ("library://artist/127", "search"),
    ],
)
async def test_search_within_item_acts_as_user(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_content_id: str,
    listing: str,
) -> None:
    """A search inside an album, playlist or artist runs as the searching user."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music = music_assistant_client.music
    music.search = AsyncMock(return_value=SearchResults())
    user = LinkedUser(
        provider=AuthProviderType.HOME_ASSISTANT,
        user_id="c7a700ca85784a458e210da573fab731",
        required=False,
    )

    await async_search_media(
        music_assistant_client,
        SearchMediaQuery(search_query="track", media_content_id=media_content_id),
        user,
    )

    assert music.get_item_by_uri.call_args.kwargs["user"] == user
    assert getattr(music, listing).call_args.kwargs["user"] == user


async def test_playlist_with_album_in_its_path(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """A file playlist whose path holds "album" opens and searches as a playlist."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    uri = "filesystem_local://playlist/Playlists/Best album/mix.m3u"
    music = music_assistant_client.music
    music.get_item_by_uri.return_value = Playlist(
        item_id="Playlists/Best album/mix.m3u",
        provider="filesystem_local",
        name="mix",
        provider_mappings=set(),
    )

    result = await async_browse_media(hass, music_assistant_client, uri, DOMAIN)
    await async_search_media(
        music_assistant_client, SearchMediaQuery(search_query="x", media_content_id=uri)
    )

    assert result.media_class == MediaClass.PLAYLIST
    assert music.get_playlist_tracks.await_count == 2
    music.get_album_tracks.assert_not_awaited()


async def test_browse_unavailable_playlist(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    music_assistant_client: MagicMock,
) -> None:
    """Test browsing a playlist that is not available anymore."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.music.get_playlist_tracks = AsyncMock(
        side_effect=MediaNotFoundError("Playlist is not available")
    )

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.test_player_1",
            "media_content_id": "library://playlist/40",
            "media_content_type": MediaType.PLAYLIST,
        }
    )
    response = await client.receive_json()

    assert not response["success"]
    assert response["error"]["message"] == "Playlist is not available"
