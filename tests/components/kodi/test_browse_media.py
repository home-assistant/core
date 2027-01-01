"""Tests for the Kodi media browser."""

from http import HTTPStatus
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from jsonrpc_base.jsonrpc import ProtocolError, TransportError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components.kodi.browse_media import (
    build_item_response,
    get_media_info,
)
from homeassistant.components.kodi.const import DOMAIN
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    BrowseError,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_integration
from .util import login_page_error

ENTITY_ID = "media_player.name"

CHANNELS = {
    "channels": [
        {
            "channelid": 917,
            "label": "Das Erste HD",
            "thumbnail": "image://pvrchannel_tv%40das_erste/",
        },
        {
            "channelid": 902,
            "label": "ZDF HD",
            "thumbnail": "image://pvrchannel_tv%40zdf/",
        },
        {
            "channelid": 850,
            "label": "3sat HD",
        },
    ]
}


def create_media_library() -> MagicMock:
    """Return a Kodi library that answers with the TV channels above."""
    library = MagicMock()
    library.get_channels = AsyncMock(return_value=CHANNELS)
    library.thumbnail_url = MagicMock(
        side_effect=lambda thumbnail: (
            f"http://1.1.1.1:8080/image/{thumbnail}" if thumbnail else None
        )
    )
    return library


@pytest.mark.parametrize(
    ("folder_id", "group", "folder_title"),
    [
        pytest.param("", "alltv", "Channels", id="tv"),
        pytest.param("radio", "allradio", "Radio", id="radio"),
    ],
)
async def test_channel_folder_lists_its_channels(
    folder_id: str, group: str, folder_title: str
) -> None:
    """A folder lists its group with the current broadcast, and has no thumbnail."""
    library = create_media_library()

    thumbnail, title, media = await get_media_info(
        library, folder_id, MediaType.CHANNEL
    )

    assert title == folder_title
    assert media == CHANNELS["channels"]
    assert thumbnail is None
    library.get_channels.assert_awaited_once_with(
        channel_group_id=group,
        properties=["thumbnail", "channeltype", "channel", "broadcastnow"],
    )


async def test_episode_asked_for_by_id_carries_its_thumbnail() -> None:
    """An episode requested through the browse image proxy returns its art."""
    library = create_media_library()
    library.call_method = AsyncMock(
        return_value={
            "episodedetails": {
                "label": "Pilot",
                "art": {"poster": "image://episode_poster/"},
                "thumbnail": "image://episode_thumb/",
            }
        }
    )

    thumbnail, title, media = await get_media_info(library, "42", MediaType.EPISODE)

    library.call_method.assert_awaited_once_with(
        "VideoLibrary.GetEpisodeDetails",
        episodeid=42,
        properties=["thumbnail", "art"],
    )
    assert thumbnail == "http://1.1.1.1:8080/image/image://episode_poster/"
    assert title == "Pilot"
    assert media is None


async def test_track_asked_for_by_id_carries_its_thumbnail() -> None:
    """A track requested through the browse image proxy returns its art."""
    library = create_media_library()
    library.call_method = AsyncMock(
        return_value={
            "songdetails": {
                "label": "Opening Theme",
                "art": {},
                "thumbnail": "image://song_thumb/",
            }
        }
    )

    thumbnail, title, media = await get_media_info(library, "7", MediaType.TRACK)

    library.call_method.assert_awaited_once_with(
        "AudioLibrary.GetSongDetails",
        songid=7,
        properties=["thumbnail", "art"],
    )
    assert thumbnail == "http://1.1.1.1:8080/image/image://song_thumb/"
    assert title == "Opening Theme"
    assert media is None


async def test_folder_without_thumbnail_leaves_header_unset() -> None:
    """Top-level category folders do not ask for a proxy URL when they have no art."""
    library = create_media_library()
    library.get_movies = AsyncMock(
        return_value={
            "movies": [
                {
                    "movieid": 1,
                    "label": "Movie With Art",
                    "art": {"poster": "image://movie_1/"},
                },
                {
                    "movieid": 2,
                    "label": "Movie Without Art",
                    "art": {},
                },
            ]
        }
    )
    get_thumbnail_url = AsyncMock(
        side_effect=lambda content_type, content_id, thumbnail_url=None: (
            f"/api/media_player_proxy/media_player.kodi/browse_media/{content_type}/{content_id}"
        )
    )

    response = await build_item_response(
        library,
        {"search_type": MediaType.MOVIE, "search_id": ""},
        get_thumbnail_url,
    )

    assert response is not None
    assert response.thumbnail is None
    assert [child.thumbnail for child in response.children] == [
        "/api/media_player_proxy/media_player.kodi/browse_media/movie/1",
        None,
    ]


async def test_container_with_thumbnail_sets_header_url() -> None:
    """A browsed show with artwork requests its header proxy URL."""
    library = create_media_library()
    library.get_seasons = AsyncMock(
        return_value={
            "seasons": [
                {
                    "seasonid": 3,
                    "tvshowid": 10,
                    "season": 1,
                    "label": "Season 1",
                    "art": {"poster": "image://season_1/"},
                }
            ]
        }
    )
    library.get_tv_show_details = AsyncMock(
        return_value={
            "tvshowdetails": {
                "label": "Example Show",
                "art": {"poster": "image://show_10/"},
            }
        }
    )
    get_thumbnail_url = AsyncMock(
        side_effect=lambda content_type, content_id, thumbnail_url=None: (
            f"/api/media_player_proxy/media_player.kodi/browse_media/{content_type}/{content_id}"
        )
    )

    response = await build_item_response(
        library,
        {"search_type": MediaType.TVSHOW, "search_id": "10"},
        get_thumbnail_url,
    )

    assert response is not None
    assert (
        response.thumbnail
        == "/api/media_player_proxy/media_player.kodi/browse_media/tvshow/10"
    )
    assert [child.thumbnail for child in response.children] == [
        "/api/media_player_proxy/media_player.kodi/browse_media/season/10/1"
    ]


async def test_season_asked_for_by_bare_season_id() -> None:
    """A bare numeric Kodi seasonid resolves its show and season number."""
    library = create_media_library()
    episodes = [{"episodeid": 101, "seasonid": 25, "tvshowid": 4, "label": "Episode 1"}]
    library.get_season_details = AsyncMock(
        return_value={"seasondetails": {"tvshowid": 4, "season": 2}}
    )
    library.get_episodes = AsyncMock(return_value={"episodes": episodes})
    library.get_seasons = AsyncMock(
        return_value={
            "seasons": [
                {
                    "season": 2,
                    "label": "Season 2",
                    "art": {"poster": "image://season_2/"},
                }
            ]
        }
    )

    thumbnail, title, media = await get_media_info(library, "25", MediaType.SEASON)

    library.get_episodes.assert_awaited_once_with(
        tv_show_id=4,
        season_id=2,
        properties=["thumbnail", "art"],
    )
    library.get_seasons.assert_awaited_once_with(
        tv_show_id=4, properties=["season", "thumbnail", "art"]
    )
    assert thumbnail == "http://1.1.1.1:8080/image/image://season_2/"
    assert title == "Season 2"
    assert media == episodes


@pytest.mark.parametrize("search_id", ["", "invalid", "²", "4/abc", "4/-1", "4/²"])
async def test_malformed_season_id_returns_not_found(search_id: str) -> None:
    """Malformed season IDs return empty media instead of raising ValueError."""
    library = create_media_library()
    library.get_episodes = AsyncMock()
    library.get_season_details = AsyncMock()

    thumbnail, title, media = await get_media_info(library, search_id, MediaType.SEASON)

    assert (thumbnail, title, media) == (None, None, None)
    library.get_episodes.assert_not_awaited()
    library.get_season_details.assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ProtocolError(-32602, "Invalid params."), id="kodi_21"),
        pytest.param(ProtocolError(-32098, "Not found."), id="kodi_22"),
    ],
)
async def test_unknown_bare_season_id_returns_not_found(error: ProtocolError) -> None:
    """The error of Kodi for an unknown seasonid maps to not found."""
    library = create_media_library()
    library.get_season_details = AsyncMock(side_effect=error)
    library.get_episodes = AsyncMock()

    thumbnail, title, media = await get_media_info(library, "999", MediaType.SEASON)

    assert (thumbnail, title, media) == (None, None, None)
    library.get_episodes.assert_not_awaited()


async def test_unexpected_protocol_error_on_season_propagates() -> None:
    """Protocol errors other than an unknown ID are not swallowed."""
    library = create_media_library()
    library.get_season_details = AsyncMock(
        side_effect=ProtocolError(-32603, "Internal error.")
    )

    with pytest.raises(ProtocolError):
        await get_media_info(library, "999", MediaType.SEASON)


async def test_unknown_composite_season_id_returns_not_found() -> None:
    """Kodi JSON-RPC -32602 Invalid params on get_episodes maps to not found."""
    library = create_media_library()
    library.get_episodes = AsyncMock(
        side_effect=ProtocolError(-32602, "Invalid params.")
    )
    library.get_season_details = AsyncMock()

    thumbnail, title, media = await get_media_info(library, "4/99", MediaType.SEASON)

    assert (thumbnail, title, media) == (None, None, None)
    library.get_season_details.assert_not_awaited()


async def test_unexpected_protocol_error_on_season_episodes_propagates() -> None:
    """Protocol errors other than -32602 from get_episodes are not swallowed."""
    library = create_media_library()
    library.get_episodes = AsyncMock(
        side_effect=ProtocolError(-32603, "Internal error.")
    )

    with pytest.raises(ProtocolError):
        await get_media_info(library, "4/99", MediaType.SEASON)


async def browse_media(
    hass: HomeAssistant, media_type: str, media_id: str | None = None
) -> dict[str, Any]:
    """Browse the media of the Kodi media player."""
    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: media_type,
    }
    if media_id is not None:
        data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID] = media_id
    response = await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.BROWSE_MEDIA,
        data,
        blocking=True,
        return_response=True,
    )
    return response[ENTITY_ID].as_dict()


@pytest.mark.parametrize(
    ("media_type", "method", "key", "id_field"),
    [
        pytest.param(MediaType.MOVIE, "get_movies", "movies", "movieid", id="movies"),
        pytest.param(
            MediaType.TVSHOW, "get_tv_shows", "tvshows", "tvshowid", id="tv_shows"
        ),
    ],
)
@pytest.mark.usefixtures("mock_connection")
async def test_titles_are_sorted_without_case_and_leading_article(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    media_type: str,
    method: str,
    key: str,
    id_field: str,
) -> None:
    """Test only a "The" at the start of a title is left out of the order."""
    titles = [
        "Zorro",
        "Theory",
        "Beyond The Sea",
        "THE CROW",
        "amelie",
        "Beyond Sunset",
        "The Abyss",
    ]
    getattr(mock_kodi, method).return_value = {
        key: [
            {id_field: index, "label": title} for index, title in enumerate(titles, 1)
        ]
    }
    await setup_integration(hass, mock_config_entry)

    result = await browse_media(hass, media_type, "")

    assert [child["title"] for child in result["children"]] == [
        "The Abyss",
        "amelie",
        "Beyond Sunset",
        "Beyond The Sea",
        "THE CROW",
        "Theory",
        "Zorro",
    ]


@pytest.mark.parametrize(
    "media_id",
    [
        pytest.param("7/1", id="show_and_season"),
        pytest.param("31", id="season_id"),
    ],
)
@pytest.mark.parametrize(
    ("seasons", "title", "image"),
    [
        pytest.param(
            [
                {"season": 0, "label": "Specials", "art": {"poster": "specials"}},
                {"season": 1, "label": "First Season", "art": {"poster": "season_1"}},
            ],
            "First Season",
            "season_1",
            id="listed",
        ),
        pytest.param(
            [
                {"season": 0, "label": "Specials", "art": {}, "thumbnail": "specials"},
                {
                    "season": 1,
                    "label": "First Season",
                    "art": {},
                    "thumbnail": "season_1",
                },
            ],
            "First Season",
            "season_1",
            id="without_poster",
        ),
        pytest.param(
            [{"season": 0, "label": "Specials", "art": {"poster": "specials"}}],
            "Season 1",
            None,
            id="not_listed",
        ),
    ],
)
async def test_season_with_a_special_first(
    media_id: str, seasons: list[dict[str, Any]], title: str, image: str | None
) -> None:
    """Test a season keeps its own title and image when Kodi sorts a special first."""
    library = create_media_library()
    library.thumbnail_url.side_effect = lambda thumbnail: thumbnail
    library.get_episodes = AsyncMock(
        return_value={
            "episodes": [
                {"episodeid": 50, "label": "Christmas Special", "season": 0},
                {"episodeid": 9, "label": "Pilot", "season": 1},
            ]
        }
    )
    library.get_season_details = AsyncMock(
        return_value={"seasondetails": {"tvshowid": 7, "season": 1}}
    )
    library.get_seasons = AsyncMock(return_value={"seasons": seasons})

    thumbnail, season_title, media = await get_media_info(
        library, media_id, MediaType.SEASON
    )

    assert season_title == title
    assert thumbnail == image
    assert [episode["label"] for episode in media] == ["Christmas Special", "Pilot"]


# Kodi leaves out the list of an empty music query, for videos it sends an empty one
NO_MUSIC = {"limits": {"start": 0, "end": 0, "total": 0}}


async def browse_media_over_websocket(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    media_type: str,
    media_id: str,
) -> dict[str, Any]:
    """Browse the media of the Kodi media player like the frontend does."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": media_type,
            "media_content_id": media_id,
        }
    )
    return await client.receive_json()


@pytest.mark.parametrize(
    ("media_type", "media_id", "replies", "title"),
    [
        pytest.param(
            MediaType.ALBUM, "", {"get_albums": NO_MUSIC}, "Albums", id="albums"
        ),
        pytest.param(
            MediaType.ARTIST,
            "",
            {"get_artists": NO_MUSIC},
            "Artists",
            id="artists",
        ),
        pytest.param(
            MediaType.MOVIE, "", {"get_movies": {"movies": []}}, "Movies", id="movies"
        ),
        pytest.param(
            MediaType.TVSHOW,
            "",
            {"get_tv_shows": {"tvshows": []}},
            "TV Shows",
            id="tv_shows",
        ),
        pytest.param(
            MediaType.CHANNEL,
            "",
            {"get_channels": {"channels": []}},
            "Channels",
            id="channels",
        ),
        pytest.param(
            MediaType.CHANNEL,
            "radio",
            {"get_channels": {"channels": []}},
            "Radio",
            id="radio",
        ),
        pytest.param(
            MediaType.ALBUM,
            "5",
            {
                "get_album_details": {"albumdetails": {"label": "Lake", "art": {}}},
                "get_songs": NO_MUSIC,
            },
            "Lake",
            id="album",
        ),
        pytest.param(
            MediaType.ARTIST,
            "5",
            {
                "get_albums": NO_MUSIC,
                "get_artist_details": {"artistdetails": {"label": "Lamp", "art": {}}},
            },
            "Lamp",
            id="artist",
        ),
        pytest.param(
            MediaType.SEASON,
            "7/1",
            {
                "get_episodes": {"episodes": []},
                "get_seasons": {
                    "seasons": [{"season": 1, "label": "First Season", "art": {}}]
                },
            },
            "First Season",
            id="season",
        ),
        pytest.param(
            MediaType.SEASON,
            "7/9",
            {"get_episodes": {"episodes": []}, "get_seasons": {"seasons": []}},
            "Season 9",
            id="season_not_listed",
        ),
    ],
)
@pytest.mark.usefixtures("mock_connection")
async def test_empty_folder(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    media_type: str,
    media_id: str,
    replies: dict[str, Any],
    title: str,
) -> None:
    """Test a folder without items opens empty."""
    for method, reply in replies.items():
        getattr(mock_kodi, method).return_value = reply
    mock_kodi.thumbnail_url.side_effect = lambda thumbnail: thumbnail
    await setup_integration(hass, mock_config_entry)

    response = await browse_media_over_websocket(
        hass, hass_ws_client, media_type, media_id
    )

    assert response["success"]
    assert response["result"]["title"] == title
    assert response["result"]["children"] == []


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            TransportError("Timed out"),
            "Could not communicate with name",
            id="transport",
        ),
        pytest.param(
            ProtocolError(-32602, "Invalid params."),
            "name returned an error or an invalid response",
            id="protocol",
        ),
    ],
)
@pytest.mark.usefixtures("mock_connection")
async def test_kodi_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    error: Exception,
    message: str,
) -> None:
    """Test a failed Kodi request tells the frontend what went wrong."""
    mock_kodi.get_movies.side_effect = error
    await setup_integration(hass, mock_config_entry)

    response = await browse_media_over_websocket(
        hass, hass_ws_client, MediaType.MOVIE, ""
    )

    assert not response["success"]
    assert response["error"] == {"code": "unknown_error", "message": message}


@pytest.mark.usefixtures("mock_connection")
async def test_kodi_error_while_kodi_is_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
) -> None:
    """Test a failed Kodi request of a player that is off says that it is off."""
    error = TransportError("Timed out")
    mock_kodi.get_players.side_effect = error
    mock_kodi.get_movies.side_effect = error
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(BrowseError) as exc_info:
        await browse_media(hass, MediaType.MOVIE, "")

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "kodi_off"
    assert exc_info.value.translation_placeholders == {"name": "name"}
    assert exc_info.value.__cause__ is error


@pytest.mark.usefixtures("mock_connection")
async def test_kodi_error_keeps_the_credentials_out_of_the_log(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the log of a failed request does not have the login of the request."""
    mock_kodi.get_movies.side_effect = login_page_error()
    await setup_integration(hass, mock_config_entry)

    response = await browse_media_over_websocket(
        hass, hass_ws_client, MediaType.MOVIE, ""
    )

    assert not response["success"]
    assert "Running async_browse_media on name failed" in caplog.text
    assert "dXNlcjpwYXNz" not in caplog.text


@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_library_folders(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the folders at the top of the media browser."""
    await setup_integration(hass, mock_config_entry)

    result = await browse_media(hass, "library", "")

    assert [
        (
            child["title"],
            child["media_content_type"],
            child["media_content_id"],
            child["can_play"],
            child["can_expand"],
        )
        for child in result["children"]
        if not child["media_content_id"].startswith("media-source://")
    ] == [
        ("Music", "library_music", "", False, True),
        ("Movies", "movie", "", False, True),
        ("TV shows", "tvshow", "", False, True),
        ("Channels", "channel", "", False, True),
        ("Radio", "channel", "radio", False, True),
    ]


@pytest.mark.parametrize(
    ("media_type", "media_id", "can_play", "children"),
    [
        pytest.param(MediaType.TVSHOW, "", False, [("4", True)], id="tv_shows"),
        pytest.param(MediaType.TVSHOW, "4", True, [("4/1", True)], id="tv_show"),
        pytest.param(MediaType.SEASON, "4/1", True, [("11", True)], id="season"),
    ],
)
@pytest.mark.usefixtures("mock_connection")
async def test_tv_shows_and_seasons_can_be_played(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    media_type: str,
    media_id: str,
    can_play: bool,
    children: list[tuple[str, bool]],
) -> None:
    """Test a TV show and a season can be played, but not the list of TV shows."""
    show = {"tvshowid": 4, "label": "Example Show", "art": {}}
    season = {
        "seasonid": 25,
        "tvshowid": 4,
        "season": 1,
        "label": "Season 1",
        "art": {},
    }
    mock_kodi.get_tv_shows.return_value = {"tvshows": [show]}
    mock_kodi.get_tv_show_details.return_value = {"tvshowdetails": show}
    mock_kodi.get_seasons.return_value = {"seasons": [season]}
    mock_kodi.get_episodes.return_value = {
        "episodes": [{"episodeid": 11, "label": "1x01. Pilot", "art": {}}]
    }
    await setup_integration(hass, mock_config_entry)

    result = await browse_media(hass, media_type, media_id)

    assert result["can_play"] is can_play
    assert [
        (child["media_content_id"], child["can_play"]) for child in result["children"]
    ] == children


@pytest.mark.usefixtures("mock_connection")
async def test_radio_channels_can_be_played(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_kodi: MagicMock
) -> None:
    """Test a radio channel can be played, but not the folder."""
    mock_kodi.get_channels.return_value = {
        "channels": [{"channelid": 7, "label": "Example Radio", "thumbnail": ""}]
    }
    await setup_integration(hass, mock_config_entry)

    result = await browse_media(hass, MediaType.CHANNEL, "radio")

    assert result["can_play"] is False
    assert [
        (child["title"], child["media_content_id"], child["can_play"])
        for child in result["children"]
    ] == [("Example Radio", "7", True)]


INVALID_MEDIA = [
    *(
        pytest.param(media_type, media_id, id=f"{media_type}_{name}")
        for media_type in (
            MediaType.ALBUM,
            MediaType.ARTIST,
            MediaType.EPISODE,
            MediaType.MOVIE,
            MediaType.TRACK,
            MediaType.TVSHOW,
        )
        for name, media_id in (("word", "abc"), ("negative", "-1"))
    ),
    pytest.param(MediaType.SEASON, "abc", id="season"),
    pytest.param(MediaType.CHANNEL, "abc", id="channel"),
    pytest.param(MediaType.PLAYLIST, "5", id="unknown_type"),
]


@pytest.mark.parametrize(("media_type", "media_id"), INVALID_MEDIA)
@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_media_not_found(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    media_type: str,
    media_id: str,
) -> None:
    """Test media that Kodi cannot have."""
    await setup_integration(hass, mock_config_entry)

    response = await browse_media_over_websocket(
        hass, hass_ws_client, media_type, media_id
    )

    assert not response["success"]
    assert response["error"] == {
        "code": "unknown_error",
        "message": f"Media not found: {media_type} / {media_id}",
    }


@pytest.mark.parametrize(("media_type", "media_id"), INVALID_MEDIA)
@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_image_of_media_not_found(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    media_type: str,
    media_id: str,
) -> None:
    """Test the image proxy has no image for media that Kodi cannot have."""
    await setup_integration(hass, mock_config_entry)
    client = await hass_client()

    response = await client.get(
        f"/api/media_player_proxy/{ENTITY_ID}/browse_media/{media_type}/{media_id}"
    )

    assert response.status == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize(
    ("image", "status", "content"),
    [
        pytest.param("image://logo/", HTTPStatus.OK, b"logo", id="with_image"),
        pytest.param("", HTTPStatus.NOT_FOUND, b"", id="without_image"),
    ],
)
@pytest.mark.usefixtures("mock_connection")
async def test_image_of_a_channel(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    image: str,
    status: HTTPStatus,
    content: bytes,
) -> None:
    """Test the image of a channel takes one request without the channel list."""
    mock_kodi.get_channel_details.return_value = {
        "channeldetails": {"channelid": 7, "label": "Example Radio", "thumbnail": image}
    }
    mock_kodi.thumbnail_url.side_effect = lambda thumbnail: (
        f"http://1.1.1.1:8080/image/{thumbnail}" if thumbnail else None
    )
    aioclient_mock.get(
        "http://1.1.1.1:8080/image/image://logo/",
        content=b"logo",
        headers={"Content-Type": "image/png"},
    )
    await setup_integration(hass, mock_config_entry)
    client = await hass_client()

    response = await client.get(
        f"/api/media_player_proxy/{ENTITY_ID}/browse_media/channel/7"
    )

    assert response.status == status
    assert await response.read() == content
    mock_kodi.get_channel_details.assert_awaited_once_with(
        channel_id=7, properties=["thumbnail"]
    )
    mock_kodi.get_channels.assert_not_awaited()


@pytest.mark.usefixtures("mock_connection")
async def test_browse_without_media_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
) -> None:
    """Test the action lists the whole folder when it gets no media ID."""
    mock_kodi.get_movies.return_value = {
        "movies": [
            {"movieid": 1, "label": "Zorro"},
            {"movieid": 2, "label": "The Abyss"},
        ]
    }
    await setup_integration(hass, mock_config_entry)

    result = await browse_media(hass, MediaType.MOVIE)

    assert result["media_content_id"] == ""
    assert [child["title"] for child in result["children"]] == ["The Abyss", "Zorro"]


@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_season_without_media_id(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a season needs a media ID, as there is no folder of all seasons."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(BrowseError) as exc_info:
        await browse_media(hass, MediaType.SEASON)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "media_not_found"
    assert exc_info.value.translation_placeholders == {
        "media_content_type": MediaType.SEASON,
        "media_content_id": "",
    }
