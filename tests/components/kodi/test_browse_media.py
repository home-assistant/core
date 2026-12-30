"""Tests for the Kodi media browser."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from jsonrpc_base.jsonrpc import ProtocolError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.kodi.browse_media import (
    build_item_response,
    get_media_info,
)
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_integration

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


async def test_channel_folder_lists_the_channels() -> None:
    """The folder itself is listed and has no thumbnail of its own."""
    library = create_media_library()

    thumbnail, title, media = await get_media_info(library, "", MediaType.CHANNEL)

    assert title == "Channels"
    assert media == CHANNELS["channels"]
    assert thumbnail is None


async def test_channel_asked_for_by_id_carries_its_thumbnail() -> None:
    """A single channel returns the image the media player proxy serves.

    An external client fetches a browse thumbnail over
    /api/media_player_proxy/<entity>/browse_media/channel/<id>, which asks the
    integration for the image by id. Without this the view answers 404.
    """
    library = create_media_library()

    thumbnail, _, _ = await get_media_info(library, "902", MediaType.CHANNEL)

    assert thumbnail == "http://1.1.1.1:8080/image/image://pvrchannel_tv%40zdf/"


async def test_channel_without_a_thumbnail_has_no_picture() -> None:
    """Kodi does not promise a thumbnail for every channel."""
    library = create_media_library()

    thumbnail, _, _ = await get_media_info(library, "850", MediaType.CHANNEL)

    assert thumbnail is None


async def test_channel_no_longer_in_the_group_has_no_thumbnail() -> None:
    """An id that is not in the list leaves the thumbnail unset."""
    library = create_media_library()

    thumbnail, _, _ = await get_media_info(library, "123", MediaType.CHANNEL)

    assert thumbnail is None


async def test_channel_listing_asks_for_the_epg() -> None:
    """The listing needs what it shows: the current broadcast."""
    library = create_media_library()

    await get_media_info(library, "", MediaType.CHANNEL)

    assert library.get_channels.call_args.kwargs["properties"] == [
        "thumbnail",
        "channeltype",
        "channel",
        "broadcastnow",
    ]


async def test_single_channel_asks_for_no_more_than_the_thumbnail() -> None:
    """One image needs no EPG for a hundred and fifty channels."""
    library = create_media_library()

    await get_media_info(library, "902", MediaType.CHANNEL)

    assert library.get_channels.call_args.kwargs["properties"] == ["thumbnail"]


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


async def test_unknown_bare_season_id_returns_not_found() -> None:
    """Kodi JSON-RPC -32602 Invalid params on an unknown seasonid maps to not found."""
    library = create_media_library()
    library.get_season_details = AsyncMock(
        side_effect=ProtocolError(-32602, "Invalid params.")
    )
    library.get_episodes = AsyncMock()

    thumbnail, title, media = await get_media_info(library, "999", MediaType.SEASON)

    assert (thumbnail, title, media) == (None, None, None)
    library.get_episodes.assert_not_awaited()


async def test_unexpected_protocol_error_on_season_propagates() -> None:
    """Protocol errors other than -32602 are not swallowed."""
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
    hass: HomeAssistant, media_type: str, media_id: str
) -> dict[str, Any]:
    """Browse the media of the Kodi media player."""
    response = await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.BROWSE_MEDIA,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: media_type,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_id,
        },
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
