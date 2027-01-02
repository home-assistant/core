"""Tests for Plex player playback methods/services."""

from collections.abc import Awaitable, Callable
from http import HTTPStatus
from unittest.mock import Mock, patch

import pytest
import requests_mock

from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.components.plex.const import CONF_SERVER_IDENTIFIER, PLEX_URI_SCHEME
from homeassistant.components.plex.server import PlexServer
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DEFAULT_DATA, PLEX_DIRECT_URL


class MockPlexMedia:
    """Minimal mock of plexapi media object."""

    key = "key"
    viewOffset = 333
    _server = Mock(_baseurl=PLEX_DIRECT_URL)

    def __init__(self, title, mediatype) -> None:
        """Initialize the instance."""
        self.listType = mediatype
        self.title = title
        self.type = mediatype

    def section(self):
        """Return the LibrarySection."""
        return MockPlexLibrarySection()


class MockPlexLibrarySection:
    """Minimal mock of plexapi LibrarySection."""

    uuid = "00000000-0000-0000-0000-000000000000"


async def test_media_player_playback(
    hass: HomeAssistant,
    setup_plex_server,
    requests_mock: requests_mock.Mocker,
    playqueue_created,
    player_plexhtpc_resources,
) -> None:
    """Test playing media on a Plex media_player."""
    requests_mock.get("http://1.2.3.6:32400/resources", text=player_plexhtpc_resources)

    await setup_plex_server()

    media_player = "media_player.plex_plex_htpc_for_mac_plex_htpc"
    requests_mock.post("/playqueues", text=playqueue_created)
    playmedia_mock = requests_mock.get(
        "/player/playback/playMedia", status_code=HTTPStatus.OK
    )

    # Test media lookup failure
    payload = '{"library_name": "Movies", "title": "Movie 1" }'
    with (
        patch(
            "plexapi.library.LibrarySection.search",
            return_value=None,
            __qualname__="search",
        ),
        pytest.raises(HomeAssistantError) as excinfo,
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: media_player,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: payload,
            },
            True,
        )
    assert not playmedia_mock.called
    assert f"No {MediaType.MOVIE} results in 'Movies' for" in str(excinfo.value)

    movie1 = MockPlexMedia("Movie", "movie")
    movie2 = MockPlexMedia("Movie II", "movie")
    movie3 = MockPlexMedia("Movie III", "movie")

    # Test movie success
    movies = [movie1]
    with patch(
        "plexapi.library.LibrarySection.search",
        return_value=movies,
        __qualname__="search",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: media_player,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: (
                    '{"library_name": "Movies", "title": "Movie 1" }'
                ),
            },
            True,
        )
        assert playmedia_mock.called

    # Test movie success with resume
    playmedia_mock.reset()
    with patch(
        "plexapi.library.LibrarySection.search",
        return_value=movies,
        __qualname__="search",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: media_player,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: (
                    '{"library_name": "Movies", "title": "Movie 1", "resume": true}'
                ),
            },
            True,
        )
        assert playmedia_mock.called
        assert playmedia_mock.last_request.qs["offset"][0] == str(movie1.viewOffset)

    # Test movie success with media browser URL
    playmedia_mock.reset()
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: media_player,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: PLEX_URI_SCHEME
            + f"{DEFAULT_DATA[CONF_SERVER_IDENTIFIER]}/1",
        },
        True,
    )
    assert playmedia_mock.called

    # Test movie success with media browser URL and resuming
    playmedia_mock.reset()
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: media_player,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: PLEX_URI_SCHEME
            + f"{DEFAULT_DATA[CONF_SERVER_IDENTIFIER]}/1?resume=1",
        },
        True,
    )
    assert playmedia_mock.called
    assert playmedia_mock.last_request.qs["offset"][0] == "555"

    # Test movie success with legacy media browser URL
    playmedia_mock.reset()
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: media_player,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: PLEX_URI_SCHEME + "1",
        },
        True,
    )
    assert playmedia_mock.called

    # Test multiple choices with exact match
    playmedia_mock.reset()
    movies = [movie1, movie2]
    with patch(
        "plexapi.library.LibrarySection.search",
        return_value=movies,
        __qualname__="search",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: media_player,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: '{"library_name": "Movies", "title": "Movie" }',
            },
            True,
        )
        assert playmedia_mock.called

    # Test multiple choices without exact match
    playmedia_mock.reset()
    movies = [movie2, movie3]
    with (
        pytest.raises(HomeAssistantError) as excinfo,
        patch(
            "plexapi.library.LibrarySection.search",
            return_value=movies,
            __qualname__="search",
        ),
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: media_player,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: '{"library_name": "Movies", "title": "Movie" }',
            },
            True,
        )
    assert not playmedia_mock.called
    assert "Multiple matches, make content_id more specific" in str(excinfo.value)

    # Test multiple choices with allow_multiple
    movies = [movie1, movie2, movie3]
    with (
        patch(
            "plexapi.library.LibrarySection.search",
            return_value=movies,
            __qualname__="search",
        ),
        patch(
            "homeassistant.components.plex.server.PlexServer.create_playqueue"
        ) as mock_create_playqueue,
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: media_player,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: (
                    '{"library_name": "Movies",'
                    ' "title": "Movie",'
                    ' "allow_multiple": true }'
                ),
            },
            True,
        )
        assert mock_create_playqueue.call_args.args == (movies,)
        assert playmedia_mock.called

    # Test radio station
    playmedia_mock.reset()
    radio_id = "/library/sections/3/stations/1"
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: media_player,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "station",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: PLEX_URI_SCHEME
            + f"{DEFAULT_DATA[CONF_SERVER_IDENTIFIER]}/{radio_id}",
        },
        True,
    )
    assert playmedia_mock.called


@pytest.mark.parametrize(
    ("seek_position", "expected_offset"),
    [(600, "600000"), (12.3456, "12345")],
)
async def test_media_player_seek(
    hass: HomeAssistant,
    setup_plex_server: Callable[..., Awaitable[PlexServer]],
    requests_mock: requests_mock.Mocker,
    player_plexhtpc_resources: str,
    seek_position: float,
    expected_offset: str,
) -> None:
    """Test seeking sends the offset as an integer number of milliseconds."""
    requests_mock.get("http://1.2.3.6:32400/resources", text=player_plexhtpc_resources)
    seek_mock = requests_mock.get("/player/playback/seekTo", status_code=HTTPStatus.OK)

    await setup_plex_server()

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_SEEK,
        {
            TargetKey.ENTITY_ID: "media_player.plex_plex_htpc_for_mac_plex_htpc",
            MediaPlayerServiceArgument.SEEK_POSITION: seek_position,
        },
        True,
    )

    assert seek_mock.call_count == 1
    assert seek_mock.last_request.qs["offset"] == [expected_offset]
