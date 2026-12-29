"""Tests for the Jellyfin media_player platform."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.jellyfin.const import DOMAIN
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaClass,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerState,
    MediaType,
)
from homeassistant.const import (
    STATE_UNAVAILABLE,
    CommonServiceArgument,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.dt import utcnow

from . import async_load_json_fixture


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch("homeassistant.components.jellyfin.PLATFORMS", [Platform.MEDIA_PLAYER]):
        yield


@pytest.fixture(autouse=True)
def media_proxy_token() -> Generator[None]:
    """Freeze the media proxy token, which otherwise varies per run."""
    with patch("secrets.token_hex", return_value="mock_token"):
        yield


async def test_media_player(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Jellyfin media player."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)

    entry = entity_registry.async_get("media_player.jellyfin_device")
    assert entry

    assert len(mock_api.sessions.mock_calls) == 1
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(mock_api.sessions.mock_calls) == 2

    mock_api.sessions.return_value = []
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(mock_api.sessions.mock_calls) == 3

    device = device_registry.async_get(entry.device_id)
    assert device
    assert device.configuration_url is None
    assert device.connections == set()
    assert device.entry_type is None
    assert device.hw_version is None
    assert device.identifiers == {(DOMAIN, "DEVICE-UUID")}
    assert device.manufacturer == "Jellyfin"
    assert device.name == "JELLYFIN-DEVICE"
    assert device.sw_version == "1.0.0"


async def test_media_player_music(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test the Jellyfin media player."""
    state = hass.states.get("media_player.jellyfin_device_four")

    assert state
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) is None
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "JELLYFIN DEVICE FOUR"
    )
    assert state.attributes.get(EntityStateAttribute.ICON) is None
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL) == 1.0
    )
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED)
        is False
    )
    assert state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_DURATION) == 73
    assert state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_POSITION) == 22
    assert state.attributes.get(
        MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
    )
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID)
        == "MUSIC-UUID"
    )
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE)
        == MediaType.MUSIC
    )
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_ALBUM_NAME)
        == "ALBUM"
    )
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_ALBUM_ARTIST)
        == "Album Artist"
    )
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_ARTIST)
        == "Contributing Artist"
    )
    assert state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_TRACK) == 1
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_SERIES_TITLE) is None
    )
    assert state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_SEASON) is None
    assert state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_EPISODE) is None
    entity_picture = state.attributes.get(EntityStateAttribute.ENTITY_PICTURE)
    assert entity_picture is not None
    assert entity_picture.startswith(
        "/api/media_player_proxy/media_player.jellyfin_device_four?token="
    )
    assert "cache=7f15194cd71877c7" in entity_picture

    entry = entity_registry.async_get(state.entity_id)
    assert entry
    assert entry.device_id is None
    assert entry.entity_category is None
    assert entry.unique_id == "SERVER-UUID-SESSION-UUID-FOUR"


async def test_services(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test Jellyfin media player services."""
    state = hass.states.get("media_player.jellyfin_device")
    assert state

    await hass.services.async_call(
        MP_DOMAIN,
        "play_media",
        {
            TargetKey.ENTITY_ID: state.entity_id,
            "media_content_type": "",
            "media_content_id": "ITEM-UUID",
        },
        blocking=True,
    )
    assert len(mock_api.remote_play_media.mock_calls) == 1
    assert mock_api.remote_play_media.mock_calls[0].args == (
        "SESSION-UUID",
        ["ITEM-UUID"],
        "PlayNow",
    )

    await hass.services.async_call(
        MP_DOMAIN,
        "media_pause",
        {
            TargetKey.ENTITY_ID: state.entity_id,
        },
        blocking=True,
    )
    assert len(mock_api.remote_pause.mock_calls) == 1

    await hass.services.async_call(
        MP_DOMAIN,
        "media_play",
        {
            TargetKey.ENTITY_ID: state.entity_id,
        },
        blocking=True,
    )
    assert len(mock_api.remote_unpause.mock_calls) == 1

    await hass.services.async_call(
        MP_DOMAIN,
        "media_play_pause",
        {
            TargetKey.ENTITY_ID: state.entity_id,
        },
        blocking=True,
    )
    assert len(mock_api.remote_playpause.mock_calls) == 1

    await hass.services.async_call(
        MP_DOMAIN,
        "media_seek",
        {
            TargetKey.ENTITY_ID: state.entity_id,
            "seek_position": 10,
        },
        blocking=True,
    )
    assert len(mock_api.remote_seek.mock_calls) == 1
    assert mock_api.remote_seek.mock_calls[0].args == (
        "SESSION-UUID",
        100000000,
    )

    await hass.services.async_call(
        MP_DOMAIN,
        "media_stop",
        {
            TargetKey.ENTITY_ID: state.entity_id,
        },
        blocking=True,
    )
    assert len(mock_api.remote_stop.mock_calls) == 1

    await hass.services.async_call(
        MP_DOMAIN,
        "volume_set",
        {
            TargetKey.ENTITY_ID: state.entity_id,
            "volume_level": 0.5,
        },
        blocking=True,
    )
    assert len(mock_api.remote_set_volume.mock_calls) == 1

    await hass.services.async_call(
        MP_DOMAIN,
        "volume_mute",
        {
            TargetKey.ENTITY_ID: state.entity_id,
            "is_volume_muted": True,
        },
        blocking=True,
    )
    assert len(mock_api.remote_mute.mock_calls) == 1

    await hass.services.async_call(
        MP_DOMAIN,
        "volume_mute",
        {
            TargetKey.ENTITY_ID: state.entity_id,
            "is_volume_muted": False,
        },
        blocking=True,
    )
    assert len(mock_api.remote_unmute.mock_calls) == 1


async def test_services_enqueue(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test Jellyfin play_media enqueue mapping."""
    state = hass.states.get("media_player.jellyfin_device")
    assert state

    cases = [
        ("add", "PlayLast"),
        ("next", "PlayNext"),
        ("play", "PlayNow"),
        ("replace", "PlayNow"),
    ]

    for enqueue_val, expected_command in cases:
        mock_api.remote_play_media.reset_mock()
        await hass.services.async_call(
            MP_DOMAIN,
            "play_media",
            {
                TargetKey.ENTITY_ID: state.entity_id,
                "media_content_type": "",
                "media_content_id": "ITEM-UUID",
                "enqueue": enqueue_val,
            },
            blocking=True,
        )
        assert len(mock_api.remote_play_media.mock_calls) == 1, (
            f"failed for enqueue={enqueue_val}"
        )
        assert mock_api.remote_play_media.mock_calls[0].args == (
            "SESSION-UUID",
            ["ITEM-UUID"],
            expected_command,
        ), f"wrong command for enqueue={enqueue_val}"


async def test_services_shuffle(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test Jellyfin play_media shuffle."""
    state = hass.states.get("media_player.jellyfin_device")
    assert state

    await hass.services.async_call(
        DOMAIN,
        "play_media_shuffle",
        {
            CommonServiceArgument.ENTITY_ID: state.entity_id,
            "media_content_id": "ITEM-UUID",
        },
        blocking=True,
    )
    assert mock_api.remote_play_media.mock_calls[0].args == (
        "SESSION-UUID",
        ["ITEM-UUID"],
        "PlayShuffle",
    )


async def test_browse_media(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test Jellyfin browse media."""
    client = await hass_ws_client()

    folders = mock_api.get_media_folders.return_value["Items"]
    folders.append(
        {
            "Id": "music-without-art",
            "Name": "Music",
            "Type": "CollectionFolder",
            "CollectionType": "music",
            "IsFolder": True,
            "ImageTags": {},
        }
    )

    # browse root folder
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.jellyfin_device",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    expected_child_item = {
        "title": "COLLECTION FOLDER",
        "media_class": MediaClass.DIRECTORY.value,
        "media_content_type": "collection",
        "media_content_id": "COLLECTION-FOLDER-UUID",
        "can_play": False,
        "can_expand": True,
        "can_search": True,
        "search_media_classes": None,
        "thumbnail": "http://localhost/Items/c22fd826-17fc-44f4-9b04-1eb3e8fb9173/Images/Backdrop.jpg",
        "children_media_class": None,
    }

    assert response["result"]["media_content_id"] == ""
    assert response["result"]["media_content_type"] == "root"
    assert response["result"]["title"] == "Jellyfin"
    assert (
        response["result"]["children"][1]["thumbnail"]
        == "/api/brands/integration/jellyfin/logo.png"
    )
    assert response["result"]["can_search"] is True
    assert response["result"]["children"][0] == expected_child_item

    # browse collection folder
    await client.send_json(
        {
            "id": 2,
            "type": "media_player/browse_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_type": "collection",
            "media_content_id": "COLLECTION-FOLDER-UUID",
        }
    )

    response = await client.receive_json()
    expected_child_item = {
        "title": "EPISODE",
        "media_class": MediaClass.EPISODE.value,
        "media_content_type": MediaType.EPISODE.value,
        "media_content_id": "EPISODE-UUID",
        "can_play": True,
        "can_expand": False,
        "can_search": False,
        "search_media_classes": None,
        "thumbnail": "http://localhost/Items/21af9851-8e39-43a9-9c47-513d3b9e99fc/Images/Primary.jpg",
        "children_media_class": None,
    }

    assert response["success"]
    assert response["result"]["media_content_id"] == "COLLECTION-FOLDER-UUID"
    assert response["result"]["title"] == "FOLDER"
    assert response["result"]["can_search"] is True
    assert response["result"]["children"][0] == expected_child_item

    # browse for series
    await client.send_json(
        {
            "id": 3,
            "type": "media_player/browse_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_type": "tvshow",
            "media_content_id": "SERIES-UUID",
        }
    )

    response = await client.receive_json()
    expected_child_item = {
        "title": "SEASON",
        "media_class": MediaClass.SEASON.value,
        "media_content_type": MediaType.SEASON.value,
        "media_content_id": "SEASON-UUID",
        "can_play": True,
        "can_expand": True,
        "can_search": True,
        "search_media_classes": None,
        "thumbnail": "http://localhost/Items/c22fd826-17fc-44f4-9b04-1eb3e8fb9173/Images/Backdrop.jpg",
        "children_media_class": None,
    }

    assert response["success"]
    assert response["result"]["media_content_id"] == "SERIES-UUID"
    assert response["result"]["title"] == "SERIES"
    assert response["result"]["can_search"] is True
    assert response["result"]["children"][0] == expected_child_item

    # browse for season
    await client.send_json(
        {
            "id": 4,
            "type": "media_player/browse_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_type": "season",
            "media_content_id": "SEASON-UUID",
        }
    )

    response = await client.receive_json()
    expected_child_item = {
        "title": "EPISODE",
        "media_class": MediaClass.EPISODE.value,
        "media_content_type": MediaType.EPISODE.value,
        "media_content_id": "EPISODE-UUID",
        "can_play": True,
        "can_expand": False,
        "can_search": False,
        "search_media_classes": None,
        "thumbnail": "http://localhost/Items/21af9851-8e39-43a9-9c47-513d3b9e99fc/Images/Primary.jpg",
        "children_media_class": None,
    }

    assert response["success"]
    assert response["result"]["media_content_id"] == "SEASON-UUID"
    assert response["result"]["title"] == "SEASON"
    assert response["result"]["can_search"] is True
    assert response["result"]["children"][0] == expected_child_item

    # browse for collection without children
    mock_api.user_items.side_effect = None
    mock_api.user_items.return_value = {}

    await client.send_json(
        {
            "id": 5,
            "type": "media_player/browse_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_type": "collection",
            "media_content_id": "COLLECTION-FOLDER-UUID",
        }
    )

    response = await client.receive_json()
    assert response["success"] is False
    assert response["error"]
    assert response["error"]["message"] == "Media not found: COLLECTION-FOLDER-UUID"

    # browse for non-existent item
    mock_api.get_item.side_effect = None
    mock_api.get_item.return_value = {}

    await client.send_json(
        {
            "id": 6,
            "type": "media_player/browse_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_type": "collection",
            "media_content_id": "COLLECTION-UUID-404",
        }
    )

    response = await client.receive_json()
    assert response["success"] is False
    assert response["error"]
    assert response["error"]["message"] == "Media not found: COLLECTION-UUID-404"


@pytest.mark.parametrize(
    ("item_fixture", "children_fixture", "media_class", "media_type"),
    [
        pytest.param(
            "album.json", "tracks.json", MediaClass.ALBUM, MediaType.ALBUM, id="album"
        ),
        pytest.param(
            "artist.json",
            "albums.json",
            MediaClass.ARTIST,
            MediaType.ARTIST,
            id="artist",
        ),
        pytest.param(
            "playlist.json",
            "tracks.json",
            MediaClass.PLAYLIST,
            MediaType.PLAYLIST,
            id="playlist",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_browse_media_music_folder(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_api: MagicMock,
    item_fixture: str,
    children_fixture: str,
    media_class: MediaClass,
    media_type: MediaType,
) -> None:
    """Test Jellyfin browse media of a playable music folder."""
    mock_api.get_item.side_effect = None
    mock_api.get_item.return_value = await async_load_json_fixture(hass, item_fixture)
    mock_api.user_items.side_effect = None
    mock_api.user_items.return_value = await async_load_json_fixture(
        hass, children_fixture
    )
    client = await hass_ws_client()

    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_type": media_type,
            "media_content_id": "ITEM-UUID",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    result = response["result"]
    assert result["media_class"] == media_class
    assert result["media_content_type"] == media_type
    assert result["can_play"] is True
    assert result["can_search"] is True
    assert result["children"][0]["can_play"] is True


async def test_search_media(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test Jellyfin search media."""
    client = await hass_ws_client()

    # browse root folder
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/search_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_id": "",
            "media_content_type": "",
            "search_query": "Fake Item 1",
            "media_filter_classes": ["movie"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["result"] == [
        {
            "title": "FOLDER",
            "media_class": MediaClass.DIRECTORY.value,
            "media_content_type": "library",
            "media_content_id": "FOLDER-UUID",
            "children_media_class": None,
            "can_play": False,
            "can_expand": True,
            "can_search": True,
            "search_media_classes": None,
            "not_shown": 0,
            "thumbnail": "http://localhost/Items/21af9851-8e39-43a9-9c47-513d3b9e99fc/Images/Primary.jpg",
            "children": [],
        }
    ]


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        pytest.param(
            "tracks.json",
            {
                "media_class": MediaClass.MUSIC,
                "media_content_type": MediaType.MUSIC,
                "can_play": True,
                "can_expand": False,
                "can_search": False,
            },
            id="track",
        ),
        pytest.param(
            "albums.json",
            {
                "media_class": MediaClass.ALBUM,
                "media_content_type": MediaType.ALBUM,
                "can_play": True,
                "can_expand": True,
                "can_search": True,
            },
            id="album",
        ),
        pytest.param(
            "artists.json",
            {
                "media_class": MediaClass.ARTIST,
                "media_content_type": MediaType.ARTIST,
                "can_play": True,
                "can_expand": True,
                "can_search": True,
            },
            id="artist",
        ),
        pytest.param(
            "artists-by-name.json",
            {
                "media_class": MediaClass.ARTIST,
                "media_content_type": MediaType.ARTIST,
                "can_play": True,
                "can_expand": False,
                "can_search": True,
            },
            id="artist_by_name",
        ),
        pytest.param(
            "playlists.json",
            {
                "media_class": MediaClass.PLAYLIST,
                "media_content_type": MediaType.PLAYLIST,
                "can_play": True,
                "can_expand": True,
                "can_search": True,
            },
            id="playlist",
        ),
        pytest.param(
            "videos.json",
            {
                "media_class": MediaClass.VIDEO,
                "media_content_type": MediaType.VIDEO,
                "can_play": True,
                "can_expand": False,
                "can_search": False,
            },
            id="video",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_search_media_result_types(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_api: MagicMock,
    fixture: str,
    expected: dict[str, str | bool],
) -> None:
    """Test Jellyfin search maps results from the Jellyfin item type."""
    mock_api.search_media_items.return_value = await async_load_json_fixture(
        hass, fixture
    )
    client = await hass_ws_client()

    await client.send_json_auto_id(
        {
            "type": "media_player/search_media",
            "entity_id": "media_player.jellyfin_device",
            "search_query": "Fake Item 1",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    result = response["result"]["result"][0]
    assert {key: result[key] for key in expected} == expected


@pytest.mark.usefixtures("init_integration")
async def test_search_media_in_artist(
    hass_ws_client: WebSocketGenerator,
    mock_api: MagicMock,
) -> None:
    """Test Jellyfin search inside an artist filters on the artist."""
    client = await hass_ws_client()

    await client.send_json_auto_id(
        {
            "type": "media_player/search_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_id": "ARTIST-UUID",
            "media_content_type": MediaType.ARTIST,
            "search_query": "Fake Item 1",
            "media_filter_classes": ["album"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["result"][0]["media_content_id"] == "FOLDER-UUID"
    mock_api.search_media_items.assert_not_called()
    assert mock_api.user_items.call_args.kwargs["params"] == {
        "searchTerm": "Fake Item 1",
        "Recursive": True,
        "IncludeItemTypes": "MusicAlbum",
        "Limit": 20,
        "ArtistIds": "ARTIST-UUID",
    }


@pytest.mark.parametrize(
    ("media_filter_classes", "expected_item_types"),
    [
        pytest.param([], [None], id="no_filter"),
        pytest.param(["album"], ["MusicAlbum"], id="album"),
        pytest.param(["artist"], ["MusicArtist"], id="artist"),
        pytest.param(["track"], ["Audio"], id="track"),
        pytest.param(["movie"], ["Movie"], id="movie"),
        pytest.param(["playlist"], ["Playlist"], id="playlist"),
        pytest.param(["video"], ["Video"], id="video"),
        pytest.param(
            ["directory"],
            ["CollectionFolder,AggregateFolder,Folder,BoxSet"],
            id="multiple_item_types",
        ),
        pytest.param(
            ["album", "tv_show"], ["MusicAlbum", "Series"], id="multiple_classes"
        ),
        pytest.param(["music", "track"], ["Audio"], id="shared_item_type"),
        pytest.param(["podcast"], [], id="unmapped_class"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_search_media_item_types(
    hass_ws_client: WebSocketGenerator,
    mock_api: MagicMock,
    media_filter_classes: list[str],
    expected_item_types: list[str | None],
) -> None:
    """Test Jellyfin search maps media filter classes to Jellyfin item types."""
    client = await hass_ws_client()

    await client.send_json_auto_id(
        {
            "type": "media_player/search_media",
            "entity_id": "media_player.jellyfin_device",
            "media_content_id": "",
            "media_content_type": "",
            "search_query": "Fake Item 1",
            "media_filter_classes": media_filter_classes,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    # The filter classes arrive as a set, so the search order is not fixed.
    assert sorted(
        (
            search_call.kwargs["media"]
            for search_call in mock_api.search_media_items.call_args_list
        ),
        key=str,
    ) == sorted(expected_item_types, key=str)


async def test_new_client_connected(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test Jellyfin media player reacts to new clients connecting."""
    mock_api.sessions.return_value = await async_load_json_fixture(
        hass,
        "sessions-new-client.json",
    )

    assert len(mock_api.sessions.mock_calls) == 1
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(mock_api.sessions.mock_calls) == 2

    state = hass.states.get("media_player.jellyfin_device_five")
    assert state


async def test_capabilities_updated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test supported features follow capabilities posted after the session started."""
    sessions = mock_api.sessions.return_value
    mock_api.sessions.return_value = [
        {
            **sessions[0],
            "Capabilities": {
                **sessions[0]["Capabilities"],
                "SupportedCommands": [],
                "SupportsMediaControl": False,
            },
        },
        *sessions[1:],
    ]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("media_player.jellyfin_device")
    assert state
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    mock_api.sessions.return_value = sessions
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("media_player.jellyfin_device")
    assert state
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == (
        MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.SEARCH_MEDIA
        | MediaPlayerEntityFeature.MEDIA_ENQUEUE
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_SET
    )


async def test_supports_media_control_fallback(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test that SupportsMediaControl enables controls without PlayMediaSource."""
    # SESSION-UUID-TWO has SupportsMediaControl: true but no PlayMediaSource command
    state = hass.states.get("media_player.jellyfin_device_two")

    assert state
    assert state.state == MediaPlayerState.PLAYING

    entry = entity_registry.async_get(state.entity_id)
    assert entry

    # Get the entity to check supported features
    entity = hass.data["entity_components"]["media_player"].get_entity(state.entity_id)
    features = entity.supported_features

    # Should have basic playback controls
    assert features & MediaPlayerEntityFeature.PLAY
    assert features & MediaPlayerEntityFeature.PAUSE
    assert features & MediaPlayerEntityFeature.STOP
    assert features & MediaPlayerEntityFeature.SEEK
    assert features & MediaPlayerEntityFeature.BROWSE_MEDIA
    assert features & MediaPlayerEntityFeature.PLAY_MEDIA
    assert features & MediaPlayerEntityFeature.MEDIA_ENQUEUE

    # Should also have volume controls since it has VolumeSet, Mute, and Unmute
    assert features & MediaPlayerEntityFeature.VOLUME_SET
    assert features & MediaPlayerEntityFeature.VOLUME_MUTE


async def test_set_volume_command_alternative(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test that SetVolume command (alternative to VolumeSet) enables volume control."""
    # SESSION-UUID-FOUR has SetVolume instead of VolumeSet
    state = hass.states.get("media_player.jellyfin_device_four")

    assert state

    # Get the entity to check supported features
    entity = hass.data["entity_components"]["media_player"].get_entity(state.entity_id)
    features = entity.supported_features

    # Should have volume control via SetVolume command
    assert features & MediaPlayerEntityFeature.VOLUME_SET


async def test_mute_requires_both_commands(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test that VOLUME_MUTE requires both Mute AND Unmute commands."""

    # SESSION-UUID-FIVE has only Mute (no Unmute) - should NOT have VOLUME_MUTE
    state_five = hass.states.get("media_player.jellyfin_device_five")
    assert state_five

    entity_five = hass.data["entity_components"]["media_player"].get_entity(
        state_five.entity_id
    )
    features_five = entity_five.supported_features

    # Should NOT have mute feature
    assert not (features_five & MediaPlayerEntityFeature.VOLUME_MUTE)
    # But should still have other features
    assert features_five & MediaPlayerEntityFeature.PLAY
    assert features_five & MediaPlayerEntityFeature.VOLUME_SET

    # SESSION-UUID-SIX has only Unmute (no Mute) - should NOT have VOLUME_MUTE
    state_six = hass.states.get("media_player.jellyfin_device_six")
    assert state_six

    entity_six = hass.data["entity_components"]["media_player"].get_entity(
        state_six.entity_id
    )
    features_six = entity_six.supported_features

    # Should NOT have mute feature
    assert not (features_six & MediaPlayerEntityFeature.VOLUME_MUTE)
    # But should still have other features
    assert features_six & MediaPlayerEntityFeature.PLAY
    assert features_six & MediaPlayerEntityFeature.VOLUME_SET


async def test_session_with_server_device_id_skipped(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test a session using the server ID as device ID is not a client device."""
    sessions = mock_api.sessions.return_value
    jellystat_session = {
        **sessions[0],
        "Id": "SESSION-UUID-JELLYSTAT",
        "Client": "jellystat",
        "DeviceName": "Jellyfin Server",
        "DeviceId": "SERVER-UUID",
    }
    mock_api.sessions.return_value = [*sessions, jellystat_session]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert "can not be its own via device" not in caplog.text
    assert not entity_registry.async_get_entity_id(
        MP_DOMAIN, DOMAIN, "SERVER-UUID-SESSION-UUID-JELLYSTAT"
    )

    server_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "SERVER-UUID"), mock_config_entry.entry_id
    )
    assert server_device
    assert server_device.model != "jellystat"


def _sessions_by_request(
    mock_api: MagicMock,
    sessions: list[dict[str, Any]],
    own_session_ids: list[str],
    controllable_session_ids: list[str],
) -> None:
    """Answer the plain and the controllable sessions requests differently."""
    sessions_by_id = {session["Id"]: session for session in sessions}
    mock_api.sessions.return_value = [
        sessions_by_id[session_id] for session_id in own_session_ids
    ]
    mock_api.get_sessions.return_value = [
        sessions_by_id[session_id] for session_id in controllable_session_ids
    ]


async def test_own_and_controllable_sessions_are_merged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test players come from both the plain and the controllable sessions.

    The plain request returns only the user's own sessions for a non-admin user,
    and the controllable request leaves out sessions without remote control.
    """
    sessions = mock_api.sessions.return_value
    _sessions_by_request(
        mock_api,
        sessions,
        own_session_ids=["SESSION-UUID-THREE", "SESSION-UUID-FIVE"],
        controllable_session_ids=["SESSION-UUID-TWO", "SESSION-UUID-FIVE"],
    )

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids(MP_DOMAIN)) == [
        "media_player.jellyfin_device_five",
        "media_player.jellyfin_device_three",
        "media_player.jellyfin_device_two",
    ]


async def test_controllable_session_added_without_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test a session the user may newly control shows up on the next poll."""
    sessions = mock_api.sessions.return_value
    _sessions_by_request(
        mock_api,
        sessions,
        own_session_ids=["SESSION-UUID-THREE"],
        controllable_session_ids=[],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.states.get("media_player.jellyfin_device_two")

    _sessions_by_request(
        mock_api,
        sessions,
        own_session_ids=["SESSION-UUID-THREE"],
        controllable_session_ids=["SESSION-UUID-TWO"],
    )
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("media_player.jellyfin_device_two")


async def test_controllable_session_unavailable_after_permission_revoked(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test a session the user may no longer control is unavailable on the next poll."""
    sessions = mock_api.sessions.return_value
    _sessions_by_request(
        mock_api,
        sessions,
        own_session_ids=["SESSION-UUID-THREE"],
        controllable_session_ids=["SESSION-UUID-TWO"],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get("media_player.jellyfin_device_two")
    assert state
    assert state.state != STATE_UNAVAILABLE

    _sessions_by_request(
        mock_api,
        sessions,
        own_session_ids=["SESSION-UUID-THREE"],
        controllable_session_ids=[],
    )
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("media_player.jellyfin_device_two")
    assert state
    assert state.state == STATE_UNAVAILABLE
