"""Test the base functions of the media player."""

import asyncio
from collections import OrderedDict
from enum import StrEnum
from http import HTTPStatus
import logging
from types import ModuleType
from typing import Any
from unittest.mock import patch

import aiohttp
from aiohttp import hdrs
import probatio
import pytest
from pytest_homeassistant.common import (
    MockEntityPlatform,
    MockUser,
    import_and_test_deprecated_constant,
    import_and_test_deprecated_constant_enum,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components import media_player
from homeassistant.components.media_player import (
    DOMAIN,
    BrowseMedia,
    MediaClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    SearchMedia,
    SearchMediaQuery,
    entity as media_player_entity,
)
from homeassistant.components.media_player.const import DATA_COMPONENT
from homeassistant.components.websocket_api import TYPE_RESULT
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ENTITY_MATCH_ALL,
    STATE_OFF,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceNotSupported
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
async def setup_homeassistant(hass: HomeAssistant):
    """Set up the homeassistant integration."""
    await async_setup_component(hass, "homeassistant", {})


@pytest.mark.parametrize(
    "property_suffix",
    [
        "play",
        "pause",
        "stop",
        "seek",
        "volume_set",
        "volume_mute",
        "previous_track",
        "next_track",
        "play_media",
        "select_source",
        "select_sound_mode",
        "clear_playlist",
        "shuffle_set",
        "grouping",
    ],
)
def test_support_properties(hass: HomeAssistant, property_suffix: str) -> None:
    """Test support_*** properties explicitly."""

    all_features = media_player.MediaPlayerEntityFeature(653887)
    feature = media_player.MediaPlayerEntityFeature[property_suffix.upper()]

    entity1 = MediaPlayerEntity()
    entity1.hass = hass
    entity1.platform = MockEntityPlatform(hass)
    entity1._attr_supported_features = media_player.MediaPlayerEntityFeature(0)
    entity2 = MediaPlayerEntity()
    entity2.hass = hass
    entity2.platform = MockEntityPlatform(hass)
    entity2._attr_supported_features = all_features
    entity3 = MediaPlayerEntity()
    entity3.hass = hass
    entity3.platform = MockEntityPlatform(hass)
    entity3._attr_supported_features = feature
    entity4 = MediaPlayerEntity()
    entity4.hass = hass
    entity4.platform = MockEntityPlatform(hass)
    entity4._attr_supported_features = media_player.MediaPlayerEntityFeature(
        all_features - feature
    )

    assert getattr(entity1, f"support_{property_suffix}") is False
    assert getattr(entity2, f"support_{property_suffix}") is True
    assert getattr(entity3, f"support_{property_suffix}") is True
    assert getattr(entity4, f"support_{property_suffix}") is False


@pytest.fixture
async def toggle_players(
    hass: HomeAssistant,
) -> tuple[MediaPlayerEntity, MediaPlayerEntity]:
    """Set up two players, only one of which can currently toggle."""
    await async_setup_component(hass, DOMAIN, {})
    playing = MediaPlayerEntity()
    playing.entity_id = "media_player.playing"
    playing._attr_state = media_player.MediaPlayerState.PLAYING
    playing._attr_supported_features = media_player.MediaPlayerEntityFeature.PLAY
    paused = MediaPlayerEntity()
    paused.entity_id = "media_player.paused"
    paused._attr_state = media_player.MediaPlayerState.PAUSED
    paused._attr_supported_features = (
        media_player.MediaPlayerEntityFeature.PLAY
        | media_player.MediaPlayerEntityFeature.PAUSE
    )
    await hass.data[DATA_COMPONENT].async_add_entities([playing, paused])
    return playing, paused


async def test_play_pause_target_filter(hass: HomeAssistant) -> None:
    """Only DLNA renderers can advertise a single action in the toggle picker."""
    assert await async_setup_component(hass, media_player.DOMAIN, {})
    descriptions = await async_get_all_descriptions(hass)
    toggle = descriptions[media_player.DOMAIN][MediaPlayerService.MEDIA_PLAY_PAUSE]
    features = media_player.MediaPlayerEntityFeature
    assert toggle["target"]["entity"] == [
        {
            "domain": ["media_player"],
            "supported_features": [features.PAUSE | features.PLAY],
        },
        {
            "domain": ["media_player"],
            "integration": "dlna_dmr",
            "supported_features": [features.PAUSE, features.PLAY],
        },
    ]


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(["media_player.paused", "media_player.playing"], id="multiple"),
        pytest.param("group.players", id="group"),
    ],
)
async def test_play_pause_explicit_targets(
    hass: HomeAssistant,
    toggle_players: tuple[MediaPlayerEntity, MediaPlayerEntity],
    target: str | list[str],
) -> None:
    """Validate every explicit target before toggling any player."""
    playing, paused = toggle_players
    hass.states.async_set(
        "group.players",
        STATE_OFF,
        {ATTR_ENTITY_ID: [paused.entity_id, playing.entity_id]},
    )
    with (
        patch.object(paused, "async_media_play_pause") as toggle,
        pytest.raises(ServiceNotSupported),
    ):
        await hass.services.async_call(
            DOMAIN,
            MediaPlayerService.MEDIA_PLAY_PAUSE,
            {TargetKey.ENTITY_ID: target},
            blocking=True,
        )
    toggle.assert_not_awaited()


async def test_play_pause_all(
    hass: HomeAssistant, toggle_players: tuple[MediaPlayerEntity, MediaPlayerEntity]
) -> None:
    """Skip indirect targets that cannot toggle and preserve native toggles."""
    playing, paused = toggle_players

    with (
        patch.object(playing, "async_media_play_pause") as skipped,
        patch.object(playing, "async_update_ha_state") as skipped_refresh,
        patch.object(paused, "async_update_ha_state") as refresh,
        patch.object(paused, "async_media_play_pause") as toggle,
    ):
        await hass.services.async_call(
            DOMAIN,
            MediaPlayerService.MEDIA_PLAY_PAUSE,
            {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL},
            blocking=True,
        )
    skipped.assert_not_awaited()
    skipped_refresh.assert_not_awaited()
    toggle.assert_awaited_once_with()
    refresh.assert_awaited_once_with(True)


async def test_sync_toggle_requires_both_features(
    hass: HomeAssistant, toggle_players: tuple[MediaPlayerEntity, MediaPlayerEntity]
) -> None:
    """A native synchronous toggle does not use the state-based fallback."""
    _, paused = toggle_players
    paused._attr_supported_features = media_player.MediaPlayerEntityFeature.PLAY
    with (
        patch.object(paused, "media_play_pause", create=True) as toggle,
        pytest.raises(ServiceNotSupported),
    ):
        await hass.services.async_call(
            DOMAIN,
            MediaPlayerService.MEDIA_PLAY_PAUSE,
            {TargetKey.ENTITY_ID: paused.entity_id},
            blocking=True,
        )
    toggle.assert_not_called()


async def test_get_image_http(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test get image via http command."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    state = hass.states.get("media_player.bedroom")
    assert "entity_picture_local" not in state.attributes

    client = await hass_client_no_auth()

    with patch(
        "homeassistant.components.media_player.MediaPlayerEntity.async_get_media_image",
        return_value=(b"image", "image/jpeg"),
    ):
        resp = await client.get(state.attributes["entity_picture"])
        content = await resp.read()

    assert content == b"image"


async def test_get_image_http_unauthenticated(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test get image via http with an unauthenticated client."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    client = await hass_client_no_auth()

    # Invalid token and no Authorization header: skip ban by 403
    resp = await client.get(
        "/api/media_player_proxy/media_player.bedroom?token=invalid_token"
    )
    assert resp.status == HTTPStatus.FORBIDDEN

    # An invalid Bearer token is a real auth attempt, return 401 so the ban
    # middleware can handle it.
    resp = await client.get(
        "/api/media_player_proxy/media_player.bedroom",
        headers={hdrs.AUTHORIZATION: "blabla"},
    )
    assert resp.status == HTTPStatus.UNAUTHORIZED

    # Unknown entity while unauthenticated returns 401
    resp = await client.get("/api/media_player_proxy/media_player.unknown")
    assert resp.status == HTTPStatus.UNAUTHORIZED


async def test_get_image_http_authenticated_unknown_entity(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test get image via http for an unknown entity with an authenticated client."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    client = await hass_client()

    resp = await client.get("/api/media_player_proxy/media_player.unknown")
    assert resp.status == HTTPStatus.NOT_FOUND


async def test_get_image_http_remote(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test get image url via http command."""
    with patch(
        "homeassistant.components.media_player.MediaPlayerEntity."
        "media_image_remotely_accessible",
        return_value=True,
    ):
        await async_setup_component(
            hass, DOMAIN, {"media_player": {"platform": "demo"}}
        )
        await hass.async_block_till_done()

        state = hass.states.get("media_player.bedroom")
        assert "entity_picture_local" in state.attributes

        client = await hass_client_no_auth()

        with patch(
            "homeassistant.components.media_player.MediaPlayerEntity."
            "async_get_media_image",
            return_value=(b"image", "image/jpeg"),
        ):
            resp = await client.get(state.attributes["entity_picture_local"])
            content = await resp.read()

        assert content == b"image"


async def test_get_image_http_missing_image(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test advertised local image with missing bytes returns not found."""
    with (
        patch(
            "homeassistant.components.demo.media_player.DemoYoutubePlayer.media_image_url",
            None,
        ),
        patch(
            "homeassistant.components.demo.media_player.DemoYoutubePlayer.media_image_hash",
            "missing-image",
        ),
    ):
        await async_setup_component(
            hass, "media_player", {"media_player": {"platform": "demo"}}
        )
        await hass.async_block_till_done()

        state = hass.states.get("media_player.bedroom")
        client = await hass_client_no_auth()

        with patch(
            "homeassistant.components.media_player.MediaPlayerEntity.async_get_media_image",
            return_value=(None, None),
        ):
            resp = await client.get(state.attributes["entity_picture"])

    assert resp.status == HTTPStatus.NOT_FOUND


_CREDENTIALS_URL = "http://usr51:s3cr3t99@example.com/default.jpg"


@pytest.mark.parametrize(
    ("url", "mock_kwargs", "warning_reason", "debug_detail"),
    [
        pytest.param(
            _CREDENTIALS_URL,
            {"exc": TimeoutError()},
            "TimeoutError",
            "TimeoutError",
            id="timeout",
        ),
        pytest.param(
            _CREDENTIALS_URL,
            # InvalidUrlClientError stringifies to the offending URL itself
            {"exc": aiohttp.InvalidUrlClientError(_CREDENTIALS_URL)},
            "InvalidUrlClientError",
            _CREDENTIALS_URL,
            id="exception_text_contains_url",
        ),
        pytest.param(
            _CREDENTIALS_URL,
            {"exc": aiohttp.ClientPayloadError("incomplete chunked read")},
            "ClientPayloadError",
            "incomplete chunked read",
            id="client_payload_error",
        ),
        pytest.param(
            _CREDENTIALS_URL,
            {"exc": aiohttp.ClientConnectionError("connection reset")},
            "ClientConnectionError",
            "connection reset",
            id="client_connection_error",
        ),
        pytest.param(
            _CREDENTIALS_URL,
            {"status": HTTPStatus.NOT_FOUND},
            "HTTP 404",
            "HTTP 404",
            id="http_status",
        ),
        pytest.param(
            _CREDENTIALS_URL,
            {
                "content": b"hello-world",
                "headers": {"Content-Type": "image/jpeg", "Content-Length": "9999"},
            },
            "truncated response, 11 of 9999 bytes",
            "truncated response, 11 of 9999 bytes",
            id="truncated_response",
        ),
    ],
)
async def test_get_image_http_fetch_failure_logging(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    url: str,
    mock_kwargs: dict[str, Any],
    warning_reason: str,
    debug_detail: str,
) -> None:
    """Test a failed fetch logs only the host at warning and the URL at debug."""
    with patch(
        "homeassistant.components.demo.media_player.DemoYoutubePlayer.media_image_url",
        url,
    ):
        await async_setup_component(
            hass, DOMAIN, {"media_player": {"platform": "demo"}}
        )
        await hass.async_block_till_done()

        state = hass.states.get("media_player.bedroom")
        assert "entity_picture_local" not in state.attributes

        aioclient_mock.get(url, **mock_kwargs)
        client = await hass_client_no_auth()
        resp = await client.get(state.attributes["entity_picture"])

    assert resp.status == HTTPStatus.NOT_FOUND
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert (
        f"Error retrieving proxied image from example.com: {warning_reason}" in warnings
    )
    assert not any("s3cr3t99" in message for message in warnings)
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert f"Error retrieving proxied image from {url}: {debug_detail}" in debug


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param("http://vi:pass@example.com/image.jpg", "example.com", id="host"),
        pytest.param("/local/image.jpg", "<no host>", id="no_host"),
        pytest.param("http://[invalid", "<invalid URL>", id="invalid_url"),
    ],
)
def test_url_host(url: str, expected: str) -> None:
    """Test the host logged for a failed fetch, including unparsable URLs."""
    assert media_player_entity._url_host(url) == expected


@pytest.mark.parametrize(
    ("latest_index", "requests"),
    [pytest.param(1, 1, id="evicted"), pytest.param(0, 2, id="replaced")],
)
async def test_media_image_evicted_during_fetch(
    latest_index: int, requests: int
) -> None:
    """An evicted download cannot overwrite or evict a newer cached image."""
    first = MediaPlayerEntity()
    first._attr_media_image_url = "https://example.com/first.jpg"
    second = MediaPlayerEntity()
    second._attr_media_image_url = "https://example.com/second.jpg"
    third = MediaPlayerEntity()
    third._attr_media_image_url = "https://example.com/third.jpg"
    latest = (first, second)[latest_index]
    first_started = asyncio.Event()
    resume_first = asyncio.Event()
    third_started = asyncio.Event()
    resume_third = asyncio.Event()

    async def fetch_first(_url: str) -> tuple[bytes, str]:
        first_started.set()
        await resume_first.wait()
        return b"old", "image/jpeg"

    async def fetch_third(_url: str) -> tuple[bytes, str]:
        third_started.set()
        await resume_third.wait()
        return b"third", "image/jpeg"

    with (
        patch.dict(
            media_player_entity._ENTITY_IMAGE_CACHE,
            images=OrderedDict(),
            maxsize=1,
        ),
        patch.object(
            MediaPlayerEntity, "_async_fetch_image", return_value=(b"new", "image/jpeg")
        ) as download,
        patch.object(third, "_async_fetch_image", side_effect=fetch_third),
    ):
        async with asyncio.TaskGroup() as group:
            with patch.object(first, "_async_fetch_image", side_effect=fetch_first):
                pending = group.create_task(first.async_get_media_image())
                await first_started.wait()

            await second.async_get_media_image()
            await latest.async_get_media_image()
            group.create_task(third.async_get_media_image())
            await third_started.wait()
            resume_first.set()
            assert await pending == (b"old", "image/jpeg")
            assert await latest.async_get_media_image() == (b"new", "image/jpeg")
            assert download.await_count == requests
            resume_third.set()


async def test_get_image_http_truncated_response(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test responses with Content-Length larger than the body are discarded."""
    url = "http://example.com/truncated.jpg"
    body = b"hello-world"
    headers = {"Content-Type": "image/jpeg", "Content-Length": "9999"}
    with patch(
        "homeassistant.components.demo.media_player.DemoYoutubePlayer.media_image_url",
        url,
    ):
        await async_setup_component(
            hass, "media_player", {"media_player": {"platform": "demo"}}
        )
        await hass.async_block_till_done()

        state = hass.states.get("media_player.bedroom")
        aioclient_mock.get(url, content=body, headers=headers)
        client = await hass_client_no_auth()
        resp = await client.get(state.attributes["entity_picture"])

    assert resp.status == HTTPStatus.NOT_FOUND


async def test_get_image_http_complete_response(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test responses whose body matches Content-Length are served."""
    url = "http://example.com/complete.jpg"
    body = b"hello-world"
    headers = {"Content-Type": "image/jpeg", "Content-Length": str(len(body))}
    with patch(
        "homeassistant.components.demo.media_player.DemoYoutubePlayer.media_image_url",
        url,
    ):
        await async_setup_component(
            hass, "media_player", {"media_player": {"platform": "demo"}}
        )
        await hass.async_block_till_done()

        state = hass.states.get("media_player.bedroom")
        aioclient_mock.get(url, content=body, headers=headers)
        client = await hass_client_no_auth()
        resp = await client.get(state.attributes["entity_picture"])

    assert resp.status == HTTPStatus.OK
    assert await resp.read() == body


async def test_get_image_http_content_encoding_skips_length_check(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test responses with Content-Encoding skip the body-length comparison."""
    url = "http://example.com/encoded.jpg"
    body = b"hello-world"
    headers = {
        "Content-Type": "image/jpeg",
        "Content-Length": "9999",
        "Content-Encoding": "gzip",
    }
    with patch(
        "homeassistant.components.demo.media_player.DemoYoutubePlayer.media_image_url",
        url,
    ):
        await async_setup_component(
            hass, "media_player", {"media_player": {"platform": "demo"}}
        )
        await hass.async_block_till_done()
        state = hass.states.get("media_player.bedroom")
        aioclient_mock.get(url, content=body, headers=headers)
        client = await hass_client_no_auth()
        resp = await client.get(state.attributes["entity_picture"])

    assert resp.status == HTTPStatus.OK
    assert await resp.read() == body


async def test_get_image_http_truncated_fetch_is_not_cached(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test that a truncated fetch is not cached so a later retry can succeed."""
    url = "http://example.com/recoverable.jpg"
    body = b"hello-world"
    truncated_headers = {"Content-Type": "image/jpeg", "Content-Length": "9999"}
    complete_headers = {"Content-Type": "image/jpeg", "Content-Length": str(len(body))}
    with patch(
        "homeassistant.components.demo.media_player.DemoYoutubePlayer.media_image_url",
        url,
    ):
        await async_setup_component(
            hass, "media_player", {"media_player": {"platform": "demo"}}
        )
        await hass.async_block_till_done()
        state = hass.states.get("media_player.bedroom")
        client = await hass_client_no_auth()

        aioclient_mock.get(url, content=body, headers=truncated_headers)
        resp1 = await client.get(state.attributes["entity_picture"])
        assert resp1.status == HTTPStatus.NOT_FOUND

        aioclient_mock.clear_requests()
        aioclient_mock.get(url, content=body, headers=complete_headers)
        resp2 = await client.get(state.attributes["entity_picture"])
        assert resp2.status == HTTPStatus.OK
        assert await resp2.read() == body


async def test_get_async_get_browse_image(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test get browse image."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    entity_comp = hass.data.get("entity_components", {}).get("media_player")
    assert entity_comp

    player = entity_comp.get_entity("media_player.bedroom")
    assert player

    client = await hass_client_no_auth()

    with patch(
        "homeassistant.components.media_player.MediaPlayerEntity."
        "async_get_browse_image",
        return_value=(b"image", "image/jpeg"),
    ):
        url = player.get_browse_image_url("album", "abcd")
        resp = await client.get(url)
        content = await resp.read()

    assert content == b"image"


async def test_media_browse(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Test browsing media."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    player = hass.data[DATA_COMPONENT].get_entity("media_player.browse")
    player.async_set_context(Context(user_id="other-user-id"))

    client = await hass_ws_client(hass)

    with patch(
        "homeassistant.components.demo.media_player.DemoBrowsePlayer.async_browse_media",
        return_value=BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id="mock-id",
            media_content_type="mock-type",
            title="Mock Title",
            can_play=False,
            can_expand=True,
        ),
    ) as mock_browse_media:
        await client.send_json(
            {
                "id": 5,
                "type": "media_player/browse_media",
                "entity_id": "media_player.browse",
                "media_content_type": "album",
                "media_content_id": "abcd",
            }
        )

        msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {
        "title": "Mock Title",
        "media_class": "directory",
        "media_content_type": "mock-type",
        "media_content_id": "mock-id",
        "can_play": False,
        "can_expand": True,
        "can_search": False,
        "search_media_classes": None,
        "children_media_class": None,
        "thumbnail": None,
        "not_shown": 0,
        "children": [],
    }
    assert mock_browse_media.mock_calls[0][1] == ("album", "abcd")
    assert player._context.user_id == hass_admin_user.id

    with patch(
        "homeassistant.components.demo.media_player.DemoBrowsePlayer.async_browse_media",
        return_value={"bla": "yo"},
    ):
        await client.send_json(
            {
                "id": 6,
                "type": "media_player/browse_media",
                "entity_id": "media_player.browse",
            }
        )

        msg = await client.receive_json()

    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {"bla": "yo"}


async def test_media_browse_search_media_classes(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test browse media exposes the searchable media classes of a node."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    with patch(
        "homeassistant.components.demo.media_player.DemoBrowsePlayer.async_browse_media",
        return_value=BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id="mock-id",
            media_content_type="mock-type",
            title="Mock Title",
            can_play=False,
            can_expand=True,
            can_search=True,
            search_media_classes=[MediaClass.ALBUM, MediaClass.ARTIST],
        ),
    ):
        await client.send_json(
            {
                "id": 8,
                "type": "media_player/browse_media",
                "entity_id": "media_player.browse",
            }
        )

        msg = await client.receive_json()

    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["can_search"] is True
    assert msg["result"]["search_media_classes"] == ["album", "artist"]


async def test_media_browse_service(hass: HomeAssistant) -> None:
    """Test browsing media using service call."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.demo.media_player.DemoBrowsePlayer.async_browse_media",
        return_value=BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id="mock-id",
            media_content_type="mock-type",
            title="Mock Title",
            can_play=False,
            can_expand=True,
            children=[
                BrowseMedia(
                    media_class=MediaClass.ALBUM,
                    media_content_id="album1 content id",
                    media_content_type="album",
                    title="Album 1",
                    can_play=True,
                    can_expand=True,
                ),
                BrowseMedia(
                    media_class=MediaClass.ALBUM,
                    media_content_id="album2 content id",
                    media_content_type="album",
                    title="Album 2",
                    can_play=True,
                    can_expand=True,
                ),
            ],
        ),
    ) as mock_browse_media:
        result = await hass.services.async_call(
            "media_player",
            MediaPlayerService.BROWSE_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.browse",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "album",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "title=Album*",
            },
            blocking=True,
            return_response=True,
        )

        mock_browse_media.assert_called_with(
            media_content_type="album", media_content_id="title=Album*"
        )
        browse_res: BrowseMedia = result["media_player.browse"]
        assert browse_res.title == "Mock Title"
        assert browse_res.media_class == "directory"
        assert browse_res.media_content_type == "mock-type"
        assert browse_res.media_content_id == "mock-id"
        assert browse_res.can_play is False
        assert browse_res.can_expand is True
        assert len(browse_res.children) == 2
        assert browse_res.children[0].title == "Album 1"
        assert browse_res.children[0].media_class == "album"
        assert browse_res.children[0].media_content_id == "album1 content id"
        assert browse_res.children[0].media_content_type == "album"
        assert browse_res.children[1].title == "Album 2"
        assert browse_res.children[1].media_class == "album"
        assert browse_res.children[1].media_content_id == "album2 content id"
        assert browse_res.children[1].media_content_type == "album"


async def test_media_search(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Test browsing media."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    player = hass.data[DATA_COMPONENT].get_entity("media_player.search")
    player.async_set_context(Context(user_id="other-user-id"))

    client = await hass_ws_client(hass)

    with patch(
        "homeassistant.components.demo.media_player.DemoSearchPlayer.async_search_media",
        return_value=SearchMedia(
            result=[
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id="mock-id",
                    media_content_type="mock-type",
                    title="Mock Title",
                    can_play=False,
                    can_expand=True,
                )
            ]
        ),
    ) as mock_search_media:
        await client.send_json(
            {
                "id": 7,
                "type": "media_player/search_media",
                "entity_id": "media_player.search",
                "media_content_type": "album",
                "media_content_id": "abcd",
                "search_query": "query",
                "media_filter_classes": ["album"],
            }
        )

        msg = await client.receive_json()

    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["result"] == [
        {
            "title": "Mock Title",
            "media_class": "directory",
            "media_content_type": "mock-type",
            "media_content_id": "mock-id",
            "children_media_class": None,
            "can_play": False,
            "can_expand": True,
            "can_search": False,
            "search_media_classes": None,
            "thumbnail": None,
            "not_shown": 0,
            "children": [],
        }
    ]
    assert mock_search_media.mock_calls[0].kwargs["query"] == SearchMediaQuery(
        search_query="query",
        media_content_type="album",
        media_content_id="abcd",
        media_filter_classes={MediaClass.ALBUM},
    )
    assert player._context.user_id == hass_admin_user.id


async def test_media_search_service(hass: HomeAssistant) -> None:
    """Test browsing media."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()
    expected = [
        BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id="mock-id",
            media_content_type="mock-type",
            title="Mock Title",
            can_play=False,
            can_expand=True,
            children=[],
        )
    ]

    with patch(
        "homeassistant.components.demo.media_player.DemoSearchPlayer.async_search_media",
        return_value=SearchMedia(result=expected),
    ) as mock_search_media:
        result = await hass.services.async_call(
            "media_player",
            MediaPlayerService.SEARCH_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.search",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "album",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "title=Album*",
                MediaPlayerServiceArgument.SEARCH_QUERY: "query",
                MediaPlayerServiceArgument.MEDIA_FILTER_CLASSES: ["album"],
            },
            blocking=True,
            return_response=True,
        )

    search_res: SearchMedia = result["media_player.search"]
    assert search_res.version == 1
    assert search_res.result == expected
    assert mock_search_media.mock_calls[0].kwargs["query"] == SearchMediaQuery(
        search_query="query",
        media_content_type="album",
        media_content_id="title=Album*",
        media_filter_classes={MediaClass.ALBUM},
    )


async def test_group_members_available_when_off(hass: HomeAssistant) -> None:
    """Test that group_members are still available when media_player is off."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "media_player",
        "turn_off",
        {TargetKey.ENTITY_ID: "media_player.group"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("media_player.group")
    assert state.state == STATE_OFF
    assert "group_members" in state.attributes


async def test_group_members_without_grouping_support(hass: HomeAssistant) -> None:
    """Test that group_members are exposed for a player that can not be regrouped."""
    entity = MediaPlayerEntity()
    entity.hass = hass
    entity.platform = MockEntityPlatform(hass)
    entity._attr_supported_features = media_player.MediaPlayerEntityFeature(0)

    assert "group_members" not in entity.state_attributes

    entity._attr_group_members = ["media_player.kitchen"]

    assert entity.state_attributes["group_members"] == ["media_player.kitchen"]


@pytest.mark.parametrize(
    ("input", "expected"),
    [
        ("play", MediaPlayerEnqueue.PLAY),
        ("next", MediaPlayerEnqueue.NEXT),
        ("add", MediaPlayerEnqueue.ADD),
        ("replace", MediaPlayerEnqueue.REPLACE),
    ],
)
async def test_enqueue(hass: HomeAssistant, input, expected) -> None:
    """Test that group_members are still available when media_player is off."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    # Fake group support for DemoYoutubePlayer
    with patch(
        "homeassistant.components.demo.media_player.DemoYoutubePlayer.play_media",
    ) as mock_play_media:
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": "media_player.bedroom",
                "media_content_type": "music",
                "media_content_id": "1234",
                "enqueue": input,
            },
            blocking=True,
        )

    assert len(mock_play_media.mock_calls) == 1
    assert mock_play_media.mock_calls[0][2]["enqueue"] == expected


@pytest.mark.parametrize("enqueue", [True, False])
async def test_enqueue_boolean_rejected(hass: HomeAssistant, enqueue: bool) -> None:
    """Test that a boolean enqueue value is rejected."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": "media_player.bedroom",
                "media_content_type": "music",
                "media_content_id": "1234",
                "enqueue": enqueue,
            },
            blocking=True,
        )


async def test_enqueue_alert_exclusive(hass: HomeAssistant) -> None:
    """Test that alert and enqueue cannot be used together."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": "media_player.bedroom",
                "media_content_type": "music",
                "media_content_id": "1234",
                "enqueue": "play",
                "announce": True,
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    "media_content_id",
    [
        "a/b c/d+e%2Fg{}",
        "a/b c/d+e%2D",
        "a/b c/d+e%2E",
        "2012-06%20Pool%20party%20%2F%20BBQ",
    ],
)
async def test_get_async_get_browse_image_quoting(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    media_content_id: str,
) -> None:
    """Test get browse image using media_content_id with special characters.

    async_get_browse_image() should get called with the same string that is
    passed into get_browse_image_url().
    """
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    entity_comp = hass.data.get("entity_components", {}).get("media_player")
    assert entity_comp

    player = entity_comp.get_entity("media_player.bedroom")
    assert player

    client = await hass_client_no_auth()

    with patch(
        "homeassistant.components.media_player.MediaPlayerEntity."
        "async_get_browse_image",
    ) as mock_browse_image:
        url = player.get_browse_image_url("album", media_content_id)
        await client.get(url)
        mock_browse_image.assert_called_with("album", media_content_id, None)


async def test_play_media_via_selector(hass: HomeAssistant) -> None:
    """Test play_media data under 'media' is remapped for backward compat."""
    await async_setup_component(hass, DOMAIN, {"media_player": {"platform": "demo"}})
    await hass.async_block_till_done()

    # Fake group support for DemoYoutubePlayer
    with patch(
        "homeassistant.components.demo.media_player.DemoYoutubePlayer.play_media",
    ) as mock_play_media:
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": "media_player.bedroom",
                "media": {
                    "media_content_type": "music",
                    "media_content_id": "1234",
                },
            },
            blocking=True,
        )
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": "media_player.bedroom",
                "media_content_type": "music",
                "media_content_id": "1234",
            },
            blocking=True,
        )

    assert len(mock_play_media.mock_calls) == 2
    assert mock_play_media.mock_calls[0].args == mock_play_media.mock_calls[1].args

    with pytest.raises(probatio.Invalid, match="Play media cannot contain 'media'"):
        await hass.services.async_call(
            "media_player",
            "play_media",
            {
                "media_content_id": "1234",
                "entity_id": "media_player.bedroom",
                "media": {
                    "media_content_type": "music",
                    "media_content_id": "1234",
                },
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(media_player, id="media_player"),
        pytest.param(media_player.const, id="media_player.const"),
    ],
)
@pytest.mark.parametrize(
    ("replacement", "prefix"),
    [
        pytest.param(MediaPlayerEntityStateAttribute.APP_ID, "ATTR_", id="ATTR_APP_ID"),
        pytest.param(
            MediaPlayerEntityStateAttribute.APP_NAME, "ATTR_", id="ATTR_APP_NAME"
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.ENTITY_PICTURE_LOCAL,
            "ATTR_",
            id="ATTR_ENTITY_PICTURE_LOCAL",
        ),
        pytest.param(
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST,
            "ATTR_",
            id="ATTR_INPUT_SOURCE_LIST",
        ),
        pytest.param(MediaPlayerServiceArgument.MEDIA, "ATTR_", id="ATTR_MEDIA"),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_ALBUM_ARTIST,
            "ATTR_",
            id="ATTR_MEDIA_ALBUM_ARTIST",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_ALBUM_NAME,
            "ATTR_",
            id="ATTR_MEDIA_ALBUM_NAME",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_ARTIST,
            "ATTR_",
            id="ATTR_MEDIA_ARTIST",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_CHANNEL,
            "ATTR_",
            id="ATTR_MEDIA_CHANNEL",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_DURATION,
            "ATTR_",
            id="ATTR_MEDIA_DURATION",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_EPISODE,
            "ATTR_",
            id="ATTR_MEDIA_EPISODE",
        ),
        pytest.param(
            MediaPlayerServiceArgument.MEDIA_FILTER_CLASSES,
            "ATTR_",
            id="ATTR_MEDIA_FILTER_CLASSES",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_PLAYLIST,
            "ATTR_",
            id="ATTR_MEDIA_PLAYLIST",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_POSITION,
            "ATTR_",
            id="ATTR_MEDIA_POSITION",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT,
            "ATTR_",
            id="ATTR_MEDIA_POSITION_UPDATED_AT",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_SEASON,
            "ATTR_",
            id="ATTR_MEDIA_SEASON",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_SERIES_TITLE,
            "ATTR_",
            id="ATTR_MEDIA_SERIES_TITLE",
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_TITLE, "ATTR_", id="ATTR_MEDIA_TITLE"
        ),
        pytest.param(
            MediaPlayerEntityStateAttribute.MEDIA_TRACK, "ATTR_", id="ATTR_MEDIA_TRACK"
        ),
        pytest.param(
            MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST,
            "ATTR_",
            id="ATTR_SOUND_MODE_LIST",
        ),
        pytest.param(
            MediaPlayerService.BROWSE_MEDIA, "SERVICE_", id="SERVICE_BROWSE_MEDIA"
        ),
        pytest.param(
            MediaPlayerService.CLEAR_PLAYLIST, "SERVICE_", id="SERVICE_CLEAR_PLAYLIST"
        ),
        pytest.param(MediaPlayerService.JOIN, "SERVICE_", id="SERVICE_JOIN"),
        pytest.param(
            MediaPlayerService.PLAY_MEDIA, "SERVICE_", id="SERVICE_PLAY_MEDIA"
        ),
        pytest.param(
            MediaPlayerService.SEARCH_MEDIA, "SERVICE_", id="SERVICE_SEARCH_MEDIA"
        ),
        pytest.param(
            MediaPlayerService.SELECT_SOUND_MODE,
            "SERVICE_",
            id="SERVICE_SELECT_SOUND_MODE",
        ),
        pytest.param(
            MediaPlayerService.SELECT_SOURCE, "SERVICE_", id="SERVICE_SELECT_SOURCE"
        ),
        pytest.param(MediaPlayerService.UNJOIN, "SERVICE_", id="SERVICE_UNJOIN"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: StrEnum,
    prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, prefix, "2028.2.0"
    )


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(media_player, id="media_player"),
        pytest.param(media_player.const, id="media_player.const"),
    ],
)
@pytest.mark.parametrize(
    ("constant_name", "replacement_name", "replacement"),
    [
        pytest.param(
            "ATTR_MEDIA_ANNOUNCE",
            "MediaPlayerServiceArgument.ANNOUNCE",
            MediaPlayerServiceArgument.ANNOUNCE,
            id="ATTR_MEDIA_ANNOUNCE",
        ),
        pytest.param(
            "ATTR_MEDIA_ENQUEUE",
            "MediaPlayerServiceArgument.ENQUEUE",
            MediaPlayerServiceArgument.ENQUEUE,
            id="ATTR_MEDIA_ENQUEUE",
        ),
        pytest.param(
            "ATTR_MEDIA_EXTRA",
            "MediaPlayerServiceArgument.EXTRA",
            MediaPlayerServiceArgument.EXTRA,
            id="ATTR_MEDIA_EXTRA",
        ),
        pytest.param(
            "ATTR_MEDIA_SEARCH_QUERY",
            "MediaPlayerServiceArgument.SEARCH_QUERY",
            MediaPlayerServiceArgument.SEARCH_QUERY,
            id="ATTR_MEDIA_SEARCH_QUERY",
        ),
        pytest.param(
            "ATTR_MEDIA_SEEK_POSITION",
            "MediaPlayerServiceArgument.SEEK_POSITION",
            MediaPlayerServiceArgument.SEEK_POSITION,
            id="ATTR_MEDIA_SEEK_POSITION",
        ),
    ],
)
def test_deprecated_renamed_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    constant_name: str,
    replacement_name: str,
    replacement: MediaPlayerServiceArgument,
) -> None:
    """Test deprecated constants replaced by a differently named member."""
    import_and_test_deprecated_constant(
        caplog, module, constant_name, replacement_name, replacement, "2028.2.0"
    )


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(media_player, id="media_player"),
        pytest.param(media_player.const, id="media_player.const"),
    ],
)
@pytest.mark.parametrize(
    ("constant_name", "replacement_name", "replacement"),
    [
        pytest.param(
            "ATTR_GROUP_MEMBERS",
            "MediaPlayerEntityStateAttribute.GROUP_MEMBERS or MediaPlayerServiceArgument.GROUP_MEMBERS",
            MediaPlayerEntityStateAttribute.GROUP_MEMBERS,
            id="ATTR_GROUP_MEMBERS",
        ),
        pytest.param(
            "ATTR_INPUT_SOURCE",
            "MediaPlayerEntityStateAttribute.INPUT_SOURCE or MediaPlayerServiceArgument.SOURCE",
            MediaPlayerEntityStateAttribute.INPUT_SOURCE,
            id="ATTR_INPUT_SOURCE",
        ),
        pytest.param(
            "ATTR_MEDIA_CONTENT_ID",
            "MediaPlayerServiceArgument.MEDIA_CONTENT_ID or MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID,
            id="ATTR_MEDIA_CONTENT_ID",
        ),
        pytest.param(
            "ATTR_MEDIA_CONTENT_TYPE",
            "MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE or MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE,
            id="ATTR_MEDIA_CONTENT_TYPE",
        ),
        pytest.param(
            "ATTR_MEDIA_REPEAT",
            "MediaPlayerServiceArgument.REPEAT or MediaPlayerEntityStateAttribute.MEDIA_REPEAT",
            MediaPlayerServiceArgument.REPEAT,
            id="ATTR_MEDIA_REPEAT",
        ),
        pytest.param(
            "ATTR_MEDIA_SHUFFLE",
            "MediaPlayerServiceArgument.SHUFFLE or MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE",
            MediaPlayerServiceArgument.SHUFFLE,
            id="ATTR_MEDIA_SHUFFLE",
        ),
        pytest.param(
            "ATTR_MEDIA_VOLUME_LEVEL",
            "MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL or MediaPlayerServiceArgument.VOLUME_LEVEL",
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL,
            id="ATTR_MEDIA_VOLUME_LEVEL",
        ),
        pytest.param(
            "ATTR_MEDIA_VOLUME_MUTED",
            "MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED or MediaPlayerServiceArgument.IS_VOLUME_MUTED",
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED,
            id="ATTR_MEDIA_VOLUME_MUTED",
        ),
        pytest.param(
            "ATTR_SOUND_MODE",
            "MediaPlayerEntityStateAttribute.SOUND_MODE or MediaPlayerServiceArgument.SOUND_MODE",
            MediaPlayerEntityStateAttribute.SOUND_MODE,
            id="ATTR_SOUND_MODE",
        ),
    ],
)
def test_deprecated_constants_with_several_replacements(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    constant_name: str,
    replacement_name: str,
    replacement: StrEnum,
) -> None:
    """Test deprecated constants with several replacements."""
    import_and_test_deprecated_constant(
        caplog, module, constant_name, replacement_name, replacement, "2028.2.0"
    )


@pytest.mark.parametrize(
    ("replacement", "prefix"),
    [
        pytest.param(
            EntityStateAttribute.ENTITY_PICTURE, "ATTR_", id="ATTR_ENTITY_PICTURE"
        ),
        pytest.param(
            MediaPlayerService.MEDIA_NEXT_TRACK,
            "SERVICE_",
            id="SERVICE_MEDIA_NEXT_TRACK",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PAUSE, "SERVICE_", id="SERVICE_MEDIA_PAUSE"
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PLAY, "SERVICE_", id="SERVICE_MEDIA_PLAY"
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PLAY_PAUSE,
            "SERVICE_",
            id="SERVICE_MEDIA_PLAY_PAUSE",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            "SERVICE_",
            id="SERVICE_MEDIA_PREVIOUS_TRACK",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_SEEK, "SERVICE_", id="SERVICE_MEDIA_SEEK"
        ),
        pytest.param(
            MediaPlayerService.MEDIA_STOP, "SERVICE_", id="SERVICE_MEDIA_STOP"
        ),
        pytest.param(
            MediaPlayerService.REPEAT_SET, "SERVICE_", id="SERVICE_REPEAT_SET"
        ),
        pytest.param(
            MediaPlayerService.SHUFFLE_SET, "SERVICE_", id="SERVICE_SHUFFLE_SET"
        ),
        pytest.param(MediaPlayerService.TOGGLE, "SERVICE_", id="SERVICE_TOGGLE"),
        pytest.param(MediaPlayerService.TURN_OFF, "SERVICE_", id="SERVICE_TURN_OFF"),
        pytest.param(MediaPlayerService.TURN_ON, "SERVICE_", id="SERVICE_TURN_ON"),
        pytest.param(
            MediaPlayerService.VOLUME_DOWN, "SERVICE_", id="SERVICE_VOLUME_DOWN"
        ),
        pytest.param(
            MediaPlayerService.VOLUME_MUTE, "SERVICE_", id="SERVICE_VOLUME_MUTE"
        ),
        pytest.param(
            MediaPlayerService.VOLUME_SET, "SERVICE_", id="SERVICE_VOLUME_SET"
        ),
        pytest.param(MediaPlayerService.VOLUME_UP, "SERVICE_", id="SERVICE_VOLUME_UP"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture, replacement: StrEnum, prefix: str
) -> None:
    """Test deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, media_player, replacement, prefix, "2028.2.0"
    )
