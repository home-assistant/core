"""Test the media browser interface."""

from http import HTTPStatus
from typing import Any
from unittest.mock import ANY, MagicMock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.components.squeezebox.browse_media import MEDIA_TYPE_TO_SQUEEZEBOX
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant

from .conftest import FAKE_VALID_ITEM_ID, mock_async_browse


@pytest.fixture(autouse=True)
async def setup_integration(
    hass: HomeAssistant, config_entry: MockConfigEntry, lms: MagicMock
) -> None:
    """Fixture for setting up the component."""
    with (
        patch("homeassistant.components.squeezebox.Server", return_value=lms),
        patch(
            "homeassistant.components.squeezebox.PLATFORMS",
            [Platform.MEDIA_PLAYER],
        ),
        patch(
            "homeassistant.components.squeezebox.media_player.start_server_discovery"
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)


async def test_async_browse_media_root(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test root and My Music navigation, preserving category references."""

    source = BrowseMedia(
        title="Local media",
        media_class=MediaClass.DIRECTORY,
        media_content_id="media-source://media_source",
        media_content_type="music",
        can_play=False,
        can_expand=True,
    )
    with patch(
        "homeassistant.components.squeezebox.browse_media.media_source.async_browse_media",
        return_value=MagicMock(domain=None, children=[source]),
    ) as browse_source:
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": "library",
            }
        )
        response = await client.receive_json()
        assert response["success"]
        result = response["result"]
        assert result["can_search"] is True
        children = result["children"]
        assert [
            (item["title"], item["media_content_id"], item["media_content_type"])
            for item in children
        ] == [
            ("Favorites", "favorites", "favorites"),
            ("My Music", "my music", "my music"),
            ("Apps", "apps", "apps"),
            ("Radios", "radios", "radios"),
            ("Local media", "media-source://media_source", "music"),
        ]
        assert children[1]["can_expand"]
        assert children[1]["can_search"]
        assert not children[1]["can_play"]
        assert all(
            item["thumbnail"] == "/api/brands/integration/squeezebox/logo.png"
            for item in children[:4]
        )

        await client.send_json(
            {
                "id": 2,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": children[1]["media_content_id"],
                "media_content_type": children[1]["media_content_type"],
            }
        )
        response = await client.receive_json()
        assert response["success"]
        result = response["result"]
        assert result["title"] == "My Music"
        assert result["can_search"]
        assert [
            (
                item["title"],
                item["media_content_id"],
                item["media_content_type"],
                item["media_class"],
                item["can_play"],
                item["can_expand"],
                item["thumbnail"],
            )
            for item in result["children"]
        ] == [
            (
                title,
                identifier,
                identifier,
                media_class,
                True,
                True,
                None,
            )
            for title, identifier, media_class in (
                ("Artists", "artists", MediaClass.ARTIST),
                ("Albums", "albums", MediaClass.ALBUM),
                ("Tracks", "tracks", MediaClass.TRACK),
                ("Playlists", "playlists", MediaClass.PLAYLIST),
                ("Genres", "genres", MediaClass.GENRE),
                ("New Music", "new music", MediaClass.ALBUM),
                ("Album Artists", "album artists", MediaClass.ARTIST),
            )
        ]
        browse_source.assert_awaited_once()


async def test_async_search_my_music(
    hass: HomeAssistant,
    lms: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Search My Music without passing its synthetic ID to LMS."""
    player = (await lms.async_get_players())[0]
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/search_media",
            "entity_id": "media_player.test_player",
            "media_content_id": "my music",
            "media_content_type": "my music",
            "search_query": "Fake Item 1",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["result"][0]["title"] == "Fake Item 1"
    assert player.async_browse.call_args_list == [
        call(category, limit=ANY, browse_id=None, search_query="Fake Item 1")
        for category in ("albums", "titles", "artists", "genres", "playlists")
    ]


@pytest.mark.parametrize(
    ("category", "expected"),
    [
        pytest.param("library", ["Favorites", "My Music", "Radios"], id="root"),
        pytest.param(
            "my music",
            ["Artists", "Tracks", "Playlists", "Genres", "New Music", "Album Artists"],
            id="my_music",
        ),
    ],
)
async def test_async_browse_unavailable_categories(
    hass: HomeAssistant,
    lms: MagicMock,
    hass_ws_client: WebSocketGenerator,
    category: str,
    expected: list[str],
) -> None:
    """Keep availability checks for root and music categories."""

    async def mock_browse(media_type: MediaType, limit: int) -> dict | None:
        if media_type in ("apps", "albums"):
            return None
        if media_type == "titles":
            return {"items": []}
        return await mock_async_browse(media_type, limit)

    player = (await lms.async_get_players())[0]
    player.async_browse.side_effect = mock_browse
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.test_player",
            "media_content_id": category,
            "media_content_type": category,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert [item["title"] for item in response["result"]["children"]] == expected


async def test_async_search_media_root(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test searching from the root the way the media browser does."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        client = await hass_ws_client()
        # the media browser leaves out the content id and type at the root
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player",
                "search_query": "Fake Item 1",
            }
        )
        response = await client.receive_json()
        assert response["success"]
        assert response["result"]["result"][0]["title"] == "Fake Item 1"


@pytest.mark.parametrize(
    ("category", "child_count", "can_search"),
    [
        ("favorites", 4, False),
        ("artists", 4, True),
        ("albums", 4, True),
        ("playlists", 4, False),
        ("genres", 4, True),
        ("new music", 4, True),
        ("album artists", 4, True),
        ("apps", 3, False),
        ("radios", 3, False),
    ],
)
async def test_async_browse_media_with_subitems(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    category: str,
    child_count: int,
    can_search: bool,
) -> None:
    """Test each category with subitems."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": category,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        category_level = response["result"]
        assert category_level["title"] == MEDIA_TYPE_TO_SQUEEZEBOX[category]
        assert category_level["children"][0]["title"] == "Fake Item 1"
        assert category_level["children"][0]["can_search"] is can_search
        assert len(category_level["children"]) == child_count

        # Look up a subitem
        search_type = category_level["children"][0]["media_content_type"]
        search_id = category_level["children"][0]["media_content_id"]
        await client.send_json(
            {
                "id": 2,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": search_id,
                "media_content_type": search_type,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        search = response["result"]
        assert search["title"] == "Fake Item 1"
        assert search["can_search"] is can_search


async def test_async_browse_playlist(
    hass: HomeAssistant,
    lms: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the children of a playlist are tracks that can be played."""
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.test_player",
            "media_content_id": FAKE_VALID_ITEM_ID,
            "media_content_type": MediaType.PLAYLIST,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    child = response["result"]["children"][0]
    assert child["media_class"] == MediaClass.TRACK
    assert child["media_content_type"] == MediaType.TRACK
    assert child["media_content_id"] == FAKE_VALID_ITEM_ID
    assert not child["can_expand"]
    assert child["can_play"]

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: child["media_content_type"],
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: child["media_content_id"],
        },
        blocking=True,
    )
    player = (await lms.async_get_players())[0]
    player.async_browse.assert_called_with(
        "titles", limit=ANY, browse_id=("track_id", FAKE_VALID_ITEM_ID)
    )
    player.async_load_playlist.assert_called_once()


async def test_async_browse_media_for_apps(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test browsing for app category."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        category = "Apps"
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": category,
            }
        )
        response = await client.receive_json()
        assert response["success"]

        # Look up a subitem
        await client.send_json(
            {
                "id": 2,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": "app-fakecommand",
            }
        )
        response = await client.receive_json()
        assert response["success"]
        search = response["result"]
        assert search["children"][0]["title"] == "Fake Item 1"
        assert "Fake Invalid Item 1" not in search


@pytest.mark.parametrize(
    ("category", "media_filter_classes"),
    [
        ("favorites", None),
        ("artists", None),
        ("albums", None),
        ("playlists", None),
        ("genres", None),
        ("new music", None),
        ("album artists", None),
        ("albums", [MediaClass.ALBUM]),
    ],
)
async def test_async_search_media(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    category: str,
    media_filter_classes: list[MediaClass] | None,
) -> None:
    """Test each category with subitems."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": category,
                "search_query": "Fake Item 1",
                "media_filter_classes": media_filter_classes,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        category_level = response["result"]["result"]
        assert category_level[0]["title"] == "Fake Item 1"


@pytest.mark.parametrize(
    ("media_content_type", "category", "id_key", "first_item"),
    [
        pytest.param(
            MediaType.ARTIST,
            "artist",
            "artist_id",
            ("Love Album", MediaClass.ALBUM, MediaType.ALBUM, "1", True),
            id="artist",
        ),
        pytest.param(
            MediaType.GENRE,
            "genre",
            "genre_id",
            ("Love Band", MediaClass.ARTIST, MediaType.ARTIST, "1", True),
            id="genre",
        ),
    ],
)
async def test_async_search_media_in_container(
    hass: HomeAssistant,
    lms: MagicMock,
    hass_ws_client: WebSocketGenerator,
    media_content_type: MediaType,
    category: str,
    id_key: str,
    first_item: tuple[str, MediaClass, MediaType, str, bool],
) -> None:
    """Test a search inside an artist or genre also matches track titles."""

    async def mock_browse(
        category: str,
        limit: int,
        browse_id: tuple[str, str] | None = None,
        search_query: str | None = None,
    ) -> dict[str, Any]:
        items = {
            "titles": [{"id": "2", "title": "Love Song"}],
        }.get(category, [{"id": "1", "title": first_item[0]}])
        return {"title": category, "items": items}

    player = (await lms.async_get_players())[0]
    player.async_browse.side_effect = mock_browse

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/search_media",
            "entity_id": "media_player.test_player",
            "media_content_id": "42",
            "media_content_type": media_content_type,
            "search_query": "love",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert [
        (
            item["title"],
            item["media_class"],
            item["media_content_type"],
            item["media_content_id"],
            item["can_search"],
        )
        for item in response["result"]["result"]
    ] == [
        first_item,
        ("Love Song", MediaClass.TRACK, MediaType.TRACK, "2", False),
    ]
    assert player.async_browse.call_args_list == [
        call(category, limit=ANY, browse_id=(id_key, "42"), search_query="love"),
        call("titles", limit=ANY, browse_id=(id_key, "42"), search_query="love"),
    ]


async def test_async_search_media_invalid_filter(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test search_media action with invalid media_filter_class."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": "albums",
                "search_query": "Fake Item 1",
                "media_filter_classes": "movie",
            }
        )
        response = await client.receive_json()
        assert response["success"]
        assert len(response["result"]["result"]) == 0


@pytest.mark.parametrize(
    "media_content_type",
    [
        pytest.param("Fake Type", id="unknown"),
        pytest.param("artist tracks", id="internal_artist"),
        pytest.param("genre tracks", id="internal_genre"),
    ],
)
async def test_async_search_media_invalid_type(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    media_content_type: str,
) -> None:
    """Test search_media action with invalid media_content_type."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": media_content_type,
                "search_query": "Fake Item 1",
            },
        )
        response = await client.receive_json()
        assert not response["success"]
        err_message = "If specified, Media content type must be one of"
        assert err_message in response["error"]["message"]
        assert "artist tracks" not in response["error"]["message"]
        assert "genre tracks" not in response["error"]["message"]


async def test_async_search_media_not_found(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test trying to play an item that doesn't exist."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/search_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": "",
                "search_query": "Unknown Item",
            },
        )
        response = await client.receive_json()

        assert len(response["result"]["result"]) == 0


async def test_generate_playlist_for_app(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the generate_playlist for app-fakecommand media type."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        category = "Apps"
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": category,
            }
        )
        response = await client.receive_json()
        assert response["success"]

        try:
            await hass.services.async_call(
                MEDIA_PLAYER_DOMAIN,
                MediaPlayerService.PLAY_MEDIA,
                {
                    TargetKey.ENTITY_ID: "media_player.test_player",
                    MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "app-fakecommand",
                    MediaPlayerServiceArgument.MEDIA_CONTENT_ID: FAKE_VALID_ITEM_ID,
                },
                blocking=True,
            )
        except BrowseError:
            pytest.fail("generate_playlist fails for app")


async def test_async_browse_tracks(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test tracks (no subitems)."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=True,
    ):
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": "Tracks",
            }
        )
        response = await client.receive_json()
        assert response["success"]
        tracks = response["result"]
        assert tracks["title"] == "titles"
        assert len(tracks["children"]) == 4


async def test_async_browse_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Search for a non-existent item and assert error."""
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.test_player",
            "media_content_id": "0",
            "media_content_type": MediaType.ALBUM,
        }
    )
    response = await client.receive_json()
    assert not response["success"]


async def test_play_browse_item(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test play browse item."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "1234",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "album",
        },
    )


async def test_play_browse_item_nonexistent(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test trying to play an item that doesn't exist."""
    with pytest.raises(BrowseError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.test_player",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "0",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "album",
            },
            blocking=True,
        )


async def test_play_browse_item_bad_category(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test trying to play an item whose category doesn't exist."""
    with pytest.raises(BrowseError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.test_player",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "1234",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "bad_category",
            },
            blocking=True,
        )


async def test_synthetic_thumbnail_item_ids(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test synthetic ID generation and url caching for items without stable IDs."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        client = await hass_ws_client()

        await client.send_json(
            {
                "id": 1,
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": "apps",
            }
        )
        response = await client.receive_json()
        assert response["success"]

        children = response["result"]["children"]
        assert len(children) > 0
        for child in children:
            if thumbnail := child.get("thumbnail"):
                assert not thumbnail.startswith("http://lms.internal")
                assert thumbnail.startswith("/api/media_player_proxy/")


@pytest.mark.parametrize(
    ("child_index", "image_url"),
    [
        pytest.param(
            0,
            "http://lms.internal:9000/music/b35bb9e9/cover.jpg",
            id="track_artwork",
        ),
        pytest.param(
            1,
            "http://lms.internal:9000/html/images/favorites.png",
            id="synthetic_id",
        ),
    ],
)
async def test_browse_image_proxy(
    hass_client_no_auth: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    child_index: int,
    image_url: str,
) -> None:
    """Test the thumbnail of a browsed item is served through the image proxy."""
    with patch(
        "homeassistant.components.squeezebox.browse_media.is_internal_request",
        return_value=False,
    ):
        ws_client = await hass_ws_client()
        await ws_client.send_json_auto_id(
            {
                "type": "media_player/browse_media",
                "entity_id": "media_player.test_player",
                "media_content_id": "",
                "media_content_type": "albums",
            }
        )
        response = await ws_client.receive_json()
    assert response["success"]

    client = await hass_client_no_auth()
    with patch(
        "homeassistant.components.media_player.entity.async_fetch_image",
        return_value=(b"image", "image/jpeg"),
    ) as mock_fetch_image:
        image = await client.get(
            response["result"]["children"][child_index]["thumbnail"]
        )

    assert image.status == HTTPStatus.OK
    assert await image.read() == b"image"
    mock_fetch_image.assert_awaited_once_with(ANY, ANY, image_url)
