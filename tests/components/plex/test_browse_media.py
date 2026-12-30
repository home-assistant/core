"""Tests for Plex media browser."""

from http import HTTPStatus
from unittest.mock import Mock, patch

from pytest_homeassistant.typing import WebSocketGenerator
import requests_mock
from yarl import URL

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.plex import async_browse_media as async_browse_plex_media
from homeassistant.components.plex.const import CONF_SERVER_IDENTIFIER, PLEX_URI_SCHEME
from homeassistant.components.websocket_api import ERR_UNKNOWN_ERROR, TYPE_RESULT
from homeassistant.const import ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant

from .const import DEFAULT_DATA


class MockPlexShow:
    """Mock a plexapi Season instance."""

    TAG = "Directory"
    TYPE = "show"
    ratingKey = 30
    title = "TV Show"
    type = "show"

    def __iter__(self):
        """Iterate over episodes."""
        yield MockPlexSeason()

    def seasons(self):
        """Mock the seasons show method."""
        return [MockPlexSeason()]

    def episodes(self):
        """Mock the episodes show method."""
        return [MockPlexEpisode()]


class MockPlexSeason:
    """Mock a plexapi Season instance."""

    TAG = "Directory"
    TYPE = "season"
    ratingKey = 20
    title = "Season 1"
    parentTitle = "TV Show"
    type = "season"
    year = 2021

    def __iter__(self):
        """Iterate over episodes."""
        yield MockPlexEpisode()


class MockPlexEpisode:
    """Mock a plexapi Episode instance."""

    TAG = "Video"
    ratingKey = 10
    title = "Episode 1"
    grandparentTitle = "TV Show"
    seasonEpisode = "s01e01"
    type = "episode"


class MockPlexArtist:
    """Mock a plexapi Artist instance."""

    TAG = "Directory"
    TYPE = "artist"
    ratingKey = 300
    title = "Artist"
    type = "artist"

    def __iter__(self):
        """Iterate over albums."""
        yield MockPlexAlbum()

    def albums(self):
        """Mock the albums artist method."""
        return [MockPlexAlbum()]

    def tracks(self):
        """Mock the tracks artist method."""
        return [MockPlexTrack()]

    def station(self):
        """Mock the station artist method."""
        return MockPlexStation()


class MockPlexAlbum:
    """Mock a plexapi Album instance."""

    TAG = "Directory"
    ratingKey = 200
    parentTitle = "Artist"
    title = "Album"
    type = "album"
    year = 2019

    def __iter__(self):
        """Iterate over tracks."""
        yield MockPlexTrack()


class MockPlexTrack:
    """Mock a plexapi Track instance."""

    TAG = "Track"
    index = 1
    ratingKey = 100
    title = "Track 1"
    type = "track"


class MockPlexStation:
    """Mock a plexapi radio station instance."""

    TAG = "Playlist"
    key = "/library/sections/3/stations/1"
    title = "Radio Station"
    radio = True
    type = "playlist"
    _server = Mock(machineIdentifier="unique_id_123")


async def test_browse_media(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_plex_server,
    requests_mock: requests_mock.Mocker,
    hubs,
    hubs_music_library,
    media_1: str,
) -> None:
    """Test getting Plex clients from plex.tv."""
    websocket_client = await hass_ws_client(hass)

    media_players = hass.states.async_entity_ids("media_player")
    msg_id = 1

    # Browse base of Plex server
    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "server"
    assert (
        result["media_content_id"]
        == PLEX_URI_SCHEME + DEFAULT_DATA[CONF_SERVER_IDENTIFIER] + "/server"
    )
    # Library Sections + Recommended + Playlists
    assert len(result["children"]) == len(mock_plex_server.library.sections()) + 2

    music = next(iter(x for x in result["children"] if x["title"] == "Music"))
    tvshows = next(iter(x for x in result["children"] if x["title"] == "TV Shows"))
    playlists = next(iter(x for x in result["children"] if x["title"] == "Playlists"))
    special_keys = ["Recommended"]

    requests_mock.get(
        f"{mock_plex_server.url_in_use}/hubs",
        text=hubs,
    )
    requests_mock.get(
        f"{mock_plex_server.url_in_use}/hubs/home/continueWatching?includeGuids=1",
        text=media_1,
    )

    # Browse into a special folder (server)
    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": "server",
            "media_content_id": PLEX_URI_SCHEME
            + f"{DEFAULT_DATA[CONF_SERVER_IDENTIFIER]}/server/{special_keys[0]}",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "server"
    assert (
        result["media_content_id"]
        == PLEX_URI_SCHEME
        + f"{DEFAULT_DATA[CONF_SERVER_IDENTIFIER]}/server/{special_keys[0]}"
    )
    assert len(result["children"]) == 4  # Hardcoded in fixture
    assert result["children"][0]["media_content_type"] == "hub"
    assert result["children"][1]["media_content_type"] == "hub"
    assert result["children"][2]["media_content_type"] == "hub"
    assert result["children"][3]["media_content_type"] == "hub"

    # Browse into a special folder (server): Continue Watching
    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": result["children"][0]["media_content_type"],
            "media_content_id": result["children"][0]["media_content_id"],
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "hub"
    assert result["title"] == "Continue Watching"
    assert result["children"][0]["media_content_id"].endswith("?resume=1")

    requests_mock.get(
        f"{mock_plex_server.url_in_use}/hubs/sections/3?includeStations=1",
        text=hubs_music_library,
    )

    # Browse into a special folder (library)
    msg_id += 1
    library_section_id = 3
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": "library",
            "media_content_id": PLEX_URI_SCHEME
            + f"{DEFAULT_DATA[CONF_SERVER_IDENTIFIER]}"
            + f"/{library_section_id}/{special_keys[0]}",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "library"
    assert (
        result["media_content_id"]
        == PLEX_URI_SCHEME
        + f"{DEFAULT_DATA[CONF_SERVER_IDENTIFIER]}"
        + f"/{library_section_id}/{special_keys[0]}"
    )
    assert len(result["children"]) == 1

    # Browse into a library radio station hub
    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": result["children"][0]["media_content_type"],
            "media_content_id": result["children"][0]["media_content_id"],
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "hub"
    assert len(result["children"]) == 3
    assert result["children"][0]["title"] == "Library Radio"

    # Browse into a Plex TV show library
    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": tvshows["media_content_type"],
            "media_content_id": str(tvshows["media_content_id"]),
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "library"
    result_id = int(URL(result["media_content_id"]).name)
    # All items in section + Hubs
    assert (
        len(result["children"])
        == len(mock_plex_server.library.sectionByID(result_id).all()) + 1
    )

    # Browse into a Plex TV show
    msg_id += 1
    mock_show = MockPlexShow()
    mock_season = next(iter(mock_show))
    with patch.object(
        mock_plex_server, "fetch_item", return_value=mock_show
    ) as mock_fetch:
        await websocket_client.send_json(
            {
                "id": msg_id,
                "type": "media_player/browse_media",
                "entity_id": media_players[0],
                "media_content_type": result["children"][-1]["media_content_type"],
                "media_content_id": str(result["children"][-1]["media_content_id"]),
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "show"
    result_id = int(URL(result["media_content_id"]).name)
    assert result["title"] == mock_plex_server.fetch_item(result_id).title
    assert result["children"][0]["title"] == f"{mock_season.title} ({mock_season.year})"

    # Browse into a Plex TV show season
    msg_id += 1
    mock_episode = next(iter(mock_season))
    with patch.object(
        mock_plex_server, "fetch_item", return_value=mock_season
    ) as mock_fetch:
        await websocket_client.send_json(
            {
                "id": msg_id,
                "type": "media_player/browse_media",
                "entity_id": media_players[0],
                "media_content_type": result["children"][0]["media_content_type"],
                "media_content_id": str(result["children"][0]["media_content_id"]),
            }
        )

        msg = await websocket_client.receive_json()

    assert mock_fetch.called
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "season"
    result_id = int(URL(result["media_content_id"]).name)
    assert (
        result["title"]
        == f"{mock_season.parentTitle} - {mock_season.title} ({mock_season.year})"
    )
    assert (
        result["children"][0]["title"]
        == f"{mock_episode.seasonEpisode.upper()} - {mock_episode.title}"
    )

    # Browse into a Plex music library
    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": music["media_content_type"],
            "media_content_id": str(music["media_content_id"]),
        }
    )
    msg = await websocket_client.receive_json()

    assert msg["success"]
    result = msg["result"]
    result_id = int(URL(result["media_content_id"]).name)
    assert result["media_content_type"] == "library"
    assert result["title"] == "Music"

    # Browse into a Plex artist
    msg_id += 1
    mock_artist = MockPlexArtist()
    mock_album = next(iter(MockPlexArtist()))
    mock_track = next(iter(MockPlexAlbum()))
    with patch.object(
        mock_plex_server, "fetch_item", return_value=mock_artist
    ) as mock_fetch:
        await websocket_client.send_json(
            {
                "id": msg_id,
                "type": "media_player/browse_media",
                "entity_id": media_players[0],
                "media_content_type": result["children"][-1]["media_content_type"],
                "media_content_id": str(result["children"][-1]["media_content_id"]),
            }
        )
        msg = await websocket_client.receive_json()

    assert mock_fetch.called
    assert msg["success"]
    result = msg["result"]
    result_id = int(URL(result["media_content_id"]).name)
    assert result["media_content_type"] == "artist"
    assert result["title"] == mock_artist.title
    assert result["children"][0]["title"] == "Radio Station"
    assert result["children"][1]["title"] == f"{mock_album.title} ({mock_album.year})"

    # Browse into a Plex album
    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": result["children"][-1]["media_content_type"],
            "media_content_id": str(result["children"][-1]["media_content_id"]),
        }
    )
    msg = await websocket_client.receive_json()

    assert msg["success"]
    result = msg["result"]
    result_id = int(URL(result["media_content_id"]).name)
    assert result["media_content_type"] == "album"
    assert (
        result["title"]
        == f"{mock_artist.title} - {mock_album.title} ({mock_album.year})"
    )
    assert result["children"][0]["title"] == f"{mock_track.index}. {mock_track.title}"

    # Browse into a non-existent TV season
    unknown_key = 99999999999999
    requests_mock.get(
        f"{mock_plex_server.url_in_use}/library/metadata/{unknown_key}",
        status_code=HTTPStatus.NOT_FOUND,
    )

    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": result["children"][0]["media_content_type"],
            "media_content_id": str(unknown_key),
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_UNKNOWN_ERROR

    # Browse Plex playlists
    msg_id += 1
    await websocket_client.send_json(
        {
            "id": msg_id,
            "type": "media_player/browse_media",
            "entity_id": media_players[0],
            "media_content_type": playlists["media_content_type"],
            "media_content_id": str(playlists["media_content_id"]),
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == msg_id
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    result = msg["result"]
    assert result["media_content_type"] == "playlists"
    result_id = result["media_content_id"]


async def test_search_media(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_plex_server,
    requests_mock: requests_mock.Mocker,
    hubs,
    hubs_search: str,
) -> None:
    """Test searching Plex media from the media browser pages."""
    websocket_client = await hass_ws_client(hass)
    entity_id = hass.states.async_entity_ids("media_player")[0]
    server_uri = PLEX_URI_SCHEME + DEFAULT_DATA[CONF_SERVER_IDENTIFIER]
    msg_id = 0

    state = hass.states.get(entity_id)
    assert (
        state.attributes[ATTR_SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.SEARCH_MEDIA
    )

    async def send(message: dict) -> dict:
        nonlocal msg_id
        msg_id += 1
        await websocket_client.send_json(
            {"id": msg_id, "entity_id": entity_id, **message}
        )
        msg = await websocket_client.receive_json()
        assert msg["id"] == msg_id
        return msg

    async def browse(media_content_type: str, media_content_id: str) -> dict:
        msg = await send(
            {
                "type": "media_player/browse_media",
                "media_content_type": media_content_type,
                "media_content_id": media_content_id,
            }
        )
        assert msg["success"]
        return msg["result"]

    async def search(search_query: str, page: dict | None = None, **kwargs) -> dict:
        message = {"type": "media_player/search_media", "search_query": search_query}
        if page is not None:
            message["media_content_type"] = page["media_content_type"]
            message["media_content_id"] = page["media_content_id"]
        return await send({**message, **kwargs})

    msg = await send({"type": "media_player/browse_media"})
    root = msg["result"]
    assert root["can_search"]
    assert root["search_media_classes"] == [
        "movie",
        "tv_show",
        "episode",
        "artist",
        "album",
        "track",
        "playlist",
    ]
    children = {child["title"]: child for child in root["children"]}
    assert children["Movies"]["can_search"]
    assert children["Movies"]["search_media_classes"] is None
    assert children["TV Shows"]["search_media_classes"] == ["tv_show", "episode"]
    assert children["Music"]["search_media_classes"] == ["artist", "album", "track"]
    assert children["Playlists"]["can_search"]

    # Search the whole server from the top level
    requests_mock.get(f"{mock_plex_server.url_in_use}/hubs/search", text=hubs_search)
    msg = await search("item")
    assert msg["success"]
    hub_search_request = next(
        request
        for request in requests_mock.request_history
        if request.path == "/hubs/search"
    )
    assert hub_search_request.qs["query"] == ["item"]
    assert hub_search_request.qs["limit"] == ["20"]
    # Photos and tags are left out
    assert [
        (item["title"], item["media_content_type"], item["media_content_id"])
        for item in msg["result"]["result"]
    ] == [
        ("Movie 1 (2000)", "movie", f"{server_uri}/1"),
        ("1. Track 1", "track", f"{server_uri}/100"),
    ]

    msg = await search("item", media_filter_classes=["track"])
    assert msg["success"]
    assert [item["title"] for item in msg["result"]["result"]] == ["1. Track 1"]

    # The server page searches the same as the top level
    msg = await search("item", root, media_filter_classes=["movie"])
    assert msg["success"]
    assert [item["title"] for item in msg["result"]["result"]] == ["Movie 1 (2000)"]

    # Search a library section
    music = await browse("library", children["Music"]["media_content_id"])
    assert music["can_search"]
    section_results = {
        "artist": [MockPlexArtist()],
        "album": [MockPlexAlbum()],
        "track": [MockPlexTrack()],
    }
    with patch(
        "plexapi.library.LibrarySection.search",
        __qualname__="search",
        side_effect=lambda **kwargs: section_results[kwargs["libtype"]],
    ) as section_search:
        msg = await search("query", music)
        assert msg["success"]
        assert [item["media_class"] for item in msg["result"]["result"]] == [
            "artist",
            "album",
            "track",
        ]
        assert [call.kwargs for call in section_search.call_args_list] == [
            {"title": "query", "libtype": libtype, "maxresults": 20}
            for libtype in ("artist", "album", "track")
        ]
        assert msg["result"]["result"][0]["can_search"]

        section_search.reset_mock()
        msg = await search("query", music, media_filter_classes=["album"])
        assert msg["success"]
        assert [item["title"] for item in msg["result"]["result"]] == [
            "Artist - Album (2019)"
        ]
        # The filter skips the searches for the other item types
        assert [call.kwargs["libtype"] for call in section_search.call_args_list] == [
            "album"
        ]

    # Search within an artist
    plex_artist = MockPlexArtist()
    with patch.object(mock_plex_server, "fetch_item", return_value=plex_artist):
        artist = await browse("artist", f"{server_uri}/300")
        assert artist["can_search"]
        assert artist["search_media_classes"] == ["album", "track"]

        msg = await search("TRACK", artist)
        assert msg["success"]
        assert [item["title"] for item in msg["result"]["result"]] == ["1. Track 1"]

        with patch.object(plex_artist, "tracks") as artist_tracks:
            msg = await search("1", artist, media_filter_classes=["album"])
        assert msg["success"]
        assert msg["result"]["result"] == []
        # The filter skips fetching the tracks
        artist_tracks.assert_not_called()

    # Search within a show and an album
    with patch.object(mock_plex_server, "fetch_item", return_value=MockPlexShow()):
        msg = await search(
            "1", {"media_content_type": "show", "media_content_id": f"{server_uri}/30"}
        )
        assert msg["success"]
        assert [item["title"] for item in msg["result"]["result"]] == [
            "TV Show - Season 1 (2021)",
            "TV Show - S01E01 - Episode 1",
        ]

        msg = await search(
            "1",
            {"media_content_type": "show", "media_content_id": f"{server_uri}/30"},
            media_filter_classes=["season"],
        )
        assert msg["success"]
        assert [item["title"] for item in msg["result"]["result"]] == [
            "TV Show - Season 1 (2021)"
        ]

    with patch.object(mock_plex_server, "fetch_item", return_value=MockPlexAlbum()):
        msg = await search(
            "track",
            {"media_content_type": "album", "media_content_id": f"{server_uri}/200"},
        )
        assert msg["success"]
        assert [item["title"] for item in msg["result"]["result"]] == ["1. Track 1"]

    unknown_key = 99999999999999
    requests_mock.get(
        f"{mock_plex_server.url_in_use}/library/metadata/{unknown_key}",
        status_code=HTTPStatus.NOT_FOUND,
    )
    msg = await search(
        "query",
        {
            "media_content_type": "season",
            "media_content_id": f"{server_uri}/{unknown_key}",
        },
    )
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_UNKNOWN_ERROR

    msg = await search(
        "query",
        {
            "media_content_type": "library",
            "media_content_id": f"{PLEX_URI_SCHEME}unknown_server/1",
        },
    )
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_UNKNOWN_ERROR

    # Search the playlists
    playlists = children["Playlists"]
    msg = await search("2", playlists)
    assert msg["success"]
    assert [item["title"] for item in msg["result"]["result"]] == ["Playlist 2"]

    # Special folders are not searchable
    requests_mock.get(f"{mock_plex_server.url_in_use}/hubs", text=hubs)
    recommended = await browse("server", f"{server_uri}/server/Recommended")
    assert not recommended["can_search"]
    msg = await search("query", recommended)
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_UNKNOWN_ERROR


async def test_browse_media_other_platform_not_searchable(
    hass: HomeAssistant,
    mock_plex_server,
) -> None:
    """Test Plex pages embedded in another media player do not offer search."""
    server_uri = PLEX_URI_SCHEME + DEFAULT_DATA[CONF_SERVER_IDENTIFIER]

    for platform in ("cast", "sonos"):
        root = await async_browse_plex_media(hass, None, None, platform=platform)
        assert not root.can_search
        assert not any(child.can_search for child in root.children)

        music = await async_browse_plex_media(
            hass, "library", f"{server_uri}/3", platform=platform
        )
        assert not music.can_search
        assert not any(child.can_search for child in music.children)
