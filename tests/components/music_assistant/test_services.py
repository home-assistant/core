"""Test Music Assistant actions."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, call

from music_assistant_client.exceptions import InvalidServerVersion
from music_assistant_client.helpers import LinkedUser
from music_assistant_models.auth import AuthProviderType
from music_assistant_models.enums import MediaType
from music_assistant_models.errors import UserNotFoundError
from music_assistant_models.media_items import (
    BrowseFolder,
    Playlist,
    RecommendationFolder,
    SearchResults,
    Track,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.music_assistant.const import DOMAIN
from homeassistant.components.music_assistant.services import (
    MusicAssistantService,
    MusicAssistantServiceArgument,
)
from homeassistant.const import CommonServiceArgument
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .common import create_library_albums_from_fixture, setup_integration_from_fixtures

MOCK_USER_ID = "abc123"


async def test_search_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test music assistant search action."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)

    music_assistant_client.music.search = AsyncMock(
        return_value=SearchResults(
            albums=create_library_albums_from_fixture(),
        )
    )
    response = await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.SEARCH,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
            MusicAssistantServiceArgument.NAME: "test",
        },
        blocking=True,
        return_response=True,
    )
    assert response == snapshot


async def test_search_action_with_username(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test music assistant search action."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)

    # tests for servers supporting the username
    music_assistant_client.server_info.schema_version = 35
    music_assistant_client.music.client.send_command = AsyncMock(
        return_value={"albums": []}
    )

    # valid user ok and forwarded
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.SEARCH,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
            MusicAssistantServiceArgument.NAME: "test",
            MusicAssistantServiceArgument.USERNAME: "user_user",
        },
        blocking=True,
        return_response=True,
    )
    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "music/search",
        search_query="test",
        media_types=MediaType.ALL,
        limit=5,
        library_only=False,
        user="user_user",
        providers=None,
        require_schema=None,
    )


@pytest.mark.parametrize(
    ("user_id", "extra_data", "expected_user"),
    [
        pytest.param(
            MOCK_USER_ID,
            {},
            LinkedUser(
                provider=AuthProviderType.HOME_ASSISTANT,
                user_id=MOCK_USER_ID,
                required=False,
            ),
            id="calling user",
        ),
        pytest.param(None, {}, None, id="no calling user"),
        pytest.param(
            MOCK_USER_ID,
            {MusicAssistantServiceArgument.USERNAME: "user_user"},
            "user_user",
            id="explicit username wins",
        ),
    ],
)
async def test_search_action_acts_as_calling_user(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    user_id: str | None,
    extra_data: dict[str, str],
    expected_user: LinkedUser | str | None,
) -> None:
    """Test that the search action defaults to the user that called it."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.music.search = AsyncMock(return_value=SearchResults())

    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.SEARCH,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
            MusicAssistantServiceArgument.NAME: "test",
            **extra_data,
        },
        blocking=True,
        return_response=True,
        context=Context(user_id=user_id),
    )

    assert music_assistant_client.music.search.call_args.kwargs["user"] == expected_user


async def test_search_action_with_unknown_username(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that a username the server does not know raises a translated error."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.music.search = AsyncMock(
        side_effect=UserNotFoundError(
            "A user with user id or name nobody is not available."
        )
    )

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.SEARCH,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
                MusicAssistantServiceArgument.NAME: "test",
                MusicAssistantServiceArgument.USERNAME: "nobody",
            },
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "invalid_username"
    assert err.value.translation_placeholders == {"username": "nobody"}


@pytest.mark.parametrize(
    ("other_entry_domain", "config_entry_id", "translation_key"),
    [
        pytest.param(
            "other", "nonexistent", "service_config_entry_not_found", id="not_found"
        ),
        pytest.param(
            "other",
            "other_entry",
            "service_config_entry_wrong_domain",
            id="wrong_domain",
        ),
        pytest.param(
            DOMAIN,
            "other_entry",
            "service_config_entry_not_loaded",
            id="not_loaded",
        ),
    ],
)
async def test_search_action_invalid_config_entry(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    other_entry_domain: str,
    config_entry_id: str,
    translation_key: str,
) -> None:
    """Test the search action with a config entry that can't be used."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    # Added but not set up
    MockConfigEntry(domain=other_entry_domain, entry_id="other_entry").add_to_hass(hass)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.SEARCH,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: config_entry_id,
                MusicAssistantServiceArgument.NAME: "test",
            },
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == translation_key


@pytest.mark.parametrize(
    "media_type",
    [
        "artist",
        "album",
        "track",
        "playlist",
        "audiobook",
        "podcast",
        "radio",
    ],
)
async def test_get_library_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_type: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test music assistant get_library action."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    response = await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.GET_LIBRARY,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
            MusicAssistantServiceArgument.MEDIA_TYPE: media_type,
        },
        blocking=True,
        return_response=True,
    )
    assert response == snapshot


@pytest.mark.parametrize(
    ("favorite", "expected"),
    [(True, True), (False, False), (None, None)],
)
async def test_get_library_action_favorite_filter(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    favorite: bool | None,
    expected: bool | None,
) -> None:
    """Test the favorite filter is forwarded as given: a like, a dislike or absent."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    data = {
        CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
        MusicAssistantServiceArgument.MEDIA_TYPE: "album",
    }
    if favorite is not None:
        data[MusicAssistantServiceArgument.FAVORITE] = favorite

    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.GET_LIBRARY,
        data,
        blocking=True,
        return_response=True,
    )

    assert (
        music_assistant_client.music.get_library_albums.call_args.kwargs["favorite"]
        is expected
    )


@pytest.mark.parametrize(
    "media_type",
    [
        "artist",
        "album",
        "track",
        "playlist",
        "audiobook",
        "podcast",
        "radio",
    ],
)
async def test_get_library_action_with_username(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    media_type: str,
) -> None:
    """Test music assistant get_library action with username."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    # username supported from schema 35 and above
    music_assistant_client.server_info.schema_version = 35

    # an explicit username is forwarded to the server (which validates it)
    await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.GET_LIBRARY,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
            MusicAssistantServiceArgument.MEDIA_TYPE: media_type,
            MusicAssistantServiceArgument.USERNAME: "user_user",
        },
        blocking=True,
        return_response=True,
    )


async def test_get_library_action_with_unknown_username(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test that a username the server does not know raises a translated error."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.music.get_library_tracks = AsyncMock(
        side_effect=UserNotFoundError(
            "A user with user id or name nobody is not available."
        )
    )

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.GET_LIBRARY,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
                MusicAssistantServiceArgument.MEDIA_TYPE: "track",
                MusicAssistantServiceArgument.USERNAME: "nobody",
            },
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "invalid_username"
    assert err.value.translation_placeholders == {"username": "nobody"}


@pytest.mark.parametrize(
    ("schema_version", "extra_data", "expected_kwargs"),
    [
        pytest.param(
            101,
            {
                MusicAssistantServiceArgument.USERNAME: "john",
                MusicAssistantServiceArgument.PROVIDER: "spotify",
            },
            {
                "provider_instance_or_domain": "spotify",
                "require_schema": 101,
                "user": "john",
            },
            id="given_user_and_provider",
        ),
        pytest.param(
            101,
            {},
            {
                "provider_instance_or_domain": None,
                "require_schema": 101,
                "user": {
                    "provider": "homeassistant",
                    "user_id": "ha_user_1",
                    "required": False,
                },
            },
            id="calling_user",
        ),
        pytest.param(
            100,
            {},
            {"provider_instance_or_domain": None, "require_schema": None},
            id="older_server",
        ),
    ],
)
async def test_create_playlist_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    schema_version: int,
    extra_data: dict[str, Any],
    expected_kwargs: dict[str, Any],
) -> None:
    """Test create_playlist creates the playlist as the user and returns it."""
    music_assistant_client.server_info.schema_version = schema_version
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.send_command.return_value = Playlist(
        item_id="12", provider="library", name="Party mix", provider_mappings=set()
    ).to_dict()
    MockUser(id="ha_user_1", is_owner=True).add_to_hass(hass)
    response = await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.CREATE_PLAYLIST,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
            MusicAssistantServiceArgument.NAME: "Party mix",
        }
        | extra_data,
        blocking=True,
        return_response=True,
        context=Context(user_id="ha_user_1"),
    )
    assert music_assistant_client.send_command.call_args == call(
        "music/playlists/create_playlist",
        name="Party mix",
        media_types=None,
        strict_provider_instance=None,
        **expected_kwargs,
    )
    assert response["name"] == "Party mix"
    assert response["uri"] == "library://playlist/12"


@pytest.mark.parametrize(
    ("error", "translation_key", "translation_placeholders"),
    [
        pytest.param(
            InvalidServerVersion("Command requires schema 101"),
            "server_too_old",
            None,
            id="older_server",
        ),
        pytest.param(
            UserNotFoundError("A user with user id or name john is not available."),
            "invalid_username",
            {"username": "john"},
            id="unknown_username",
        ),
    ],
)
async def test_create_playlist_action_errors(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    error: Exception,
    translation_key: str,
    translation_placeholders: dict[str, str] | None,
) -> None:
    """Test create_playlist raises translated errors for a given username."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.send_command.side_effect = error
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            MusicAssistantService.CREATE_PLAYLIST,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
                MusicAssistantServiceArgument.NAME: "Party mix",
                MusicAssistantServiceArgument.USERNAME: "john",
            },
            blocking=True,
        )
    assert err.value.translation_key == translation_key
    assert err.value.translation_placeholders == translation_placeholders


@pytest.mark.parametrize(
    ("schema_version", "extra_data", "expected_kwargs"),
    [
        pytest.param(
            101,
            {MusicAssistantServiceArgument.USERNAME: "john"},
            {"require_schema": 101, "user": "john"},
            id="given_user",
        ),
        pytest.param(
            101,
            {},
            {
                "require_schema": 101,
                "user": {
                    "provider": "homeassistant",
                    "user_id": "ha_user_1",
                    "required": False,
                },
            },
            id="calling_user",
        ),
        pytest.param(100, {}, {"require_schema": None}, id="older_server"),
    ],
)
async def test_get_recommendations_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    schema_version: int,
    extra_data: dict[str, Any],
    expected_kwargs: dict[str, Any],
) -> None:
    """Test get_recommendations returns every row of the user, without its items."""
    music_assistant_client.server_info.schema_version = schema_version
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.send_command.return_value = [
        RecommendationFolder(
            item_id="recently_played",
            provider="recommendations",
            name="Recently played",
            enabled_by_default=True,
        ).to_dict(),
        RecommendationFolder(
            item_id="forgotten_tracks",
            provider="recommendations",
            name="Forgotten tracks",
        ).to_dict(),
    ]
    MockUser(id="ha_user_1", is_owner=True).add_to_hass(hass)
    response = await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.GET_RECOMMENDATIONS,
        {CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id} | extra_data,
        blocking=True,
        return_response=True,
        context=Context(user_id="ha_user_1"),
    )
    assert music_assistant_client.send_command.call_args_list == [
        call("music/recommendations", **expected_kwargs)
    ]
    assert response == {
        "recommendations": [
            {
                "name": "Recently played",
                "provider": "recommendations",
                "item_id": "recently_played",
            },
            {
                "name": "Forgotten tracks",
                "provider": "recommendations",
                "item_id": "forgotten_tracks",
            },
        ]
    }


@pytest.mark.parametrize(
    ("extra_data", "expected_kwargs"),
    [
        pytest.param(
            {MusicAssistantServiceArgument.USERNAME: "john"},
            {"require_schema": 101, "user": "john"},
            id="given_user",
        ),
        pytest.param(
            {},
            {
                "require_schema": 101,
                "user": {
                    "provider": "homeassistant",
                    "user_id": "ha_user_1",
                    "required": False,
                },
            },
            id="calling_user",
        ),
    ],
)
async def test_get_recommendation_items_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    extra_data: dict[str, Any],
    expected_kwargs: dict[str, Any],
) -> None:
    """Test get_recommendation_items returns the playable items of a row."""
    music_assistant_client.server_info.schema_version = 101
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.send_command.return_value = [
        Track(
            item_id="1", provider="library", name="Track 1", provider_mappings=set()
        ).to_dict(),
        BrowseFolder(item_id="folder_1", provider="library", name="Folder 1").to_dict(),
    ]
    MockUser(id="ha_user_1", is_owner=True).add_to_hass(hass)
    response = await hass.services.async_call(
        DOMAIN,
        MusicAssistantService.GET_RECOMMENDATION_ITEMS,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
            MusicAssistantServiceArgument.PROVIDER: "recommendations",
            MusicAssistantServiceArgument.ITEM_ID: "recently_played",
        }
        | extra_data,
        blocking=True,
        return_response=True,
        context=Context(user_id="ha_user_1"),
    )
    assert music_assistant_client.send_command.call_args == call(
        "music/recommendations/items",
        provider="recommendations",
        item_id="recently_played",
        providers=None,
        hide_played=False,
        **expected_kwargs,
    )
    assert [item["uri"] for item in response["items"]] == ["library://track/1"]


@pytest.mark.parametrize(
    ("service", "action_data"),
    [
        pytest.param(
            MusicAssistantService.GET_RECOMMENDATIONS, {}, id="get_recommendations"
        ),
        pytest.param(
            MusicAssistantService.GET_RECOMMENDATION_ITEMS,
            {
                MusicAssistantServiceArgument.PROVIDER: "recommendations",
                MusicAssistantServiceArgument.ITEM_ID: "recently_played",
            },
            id="get_recommendation_items",
        ),
    ],
)
@pytest.mark.parametrize(
    ("error", "translation_key", "translation_placeholders"),
    [
        pytest.param(
            InvalidServerVersion("Command requires schema 101"),
            "server_too_old",
            None,
            id="older_server",
        ),
        pytest.param(
            UserNotFoundError("A user with user id or name john is not available."),
            "invalid_username",
            {"username": "john"},
            id="unknown_username",
        ),
    ],
)
async def test_recommendation_actions_errors(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    service: MusicAssistantService,
    action_data: dict[str, str],
    error: Exception,
    translation_key: str,
    translation_placeholders: dict[str, str] | None,
) -> None:
    """Test the recommendation actions raise translated errors for a given username."""
    entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    music_assistant_client.send_command.side_effect = error
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id,
                MusicAssistantServiceArgument.USERNAME: "john",
            }
            | action_data,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == translation_key
    assert err.value.translation_placeholders == translation_placeholders
