"""Tests for explicitly authorized native audio control."""

import asyncio
from collections.abc import Generator
from copy import deepcopy
from datetime import timedelta
import math
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

import probatio
import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.mobile_app.const import (
    DATA_CONFIG_ENTRIES,
    DATA_NATIVE_AUDIO,
    DOMAIN,
)
from homeassistant.components.mobile_app.native_audio import (
    STATE_SCHEMA,
    NativeAudioChannel,
)
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture
def native_state() -> dict[str, Any]:
    """Provide safe native player metadata."""
    return {
        "session_id": "native-session",
        "sequence": 1,
        "queue_revision": 1,
        "queue_length": 1000,
        "state": "playing",
        "position": 3,
        "volume": 0.5,
        "can_next": True,
        "can_previous": False,
        "current_item": {"id": "entry-1", "title": "White noise 1"},
    }


@pytest.fixture
def channel(
    hass: HomeAssistant, native_state: dict[str, Any]
) -> Generator[NativeAudioChannel]:
    """Provide a connected and authorized test device."""
    channel = NativeAudioChannel(hass)
    channel.connect(MagicMock(), 1, "native-session")
    channel.update(native_state)
    yield channel
    channel.disconnect()


@pytest.fixture
def native_player(
    hass: HomeAssistant,
    create_registrations: tuple[dict[str, Any], dict[str, Any]],
) -> tuple[MediaPlayerEntity, NativeAudioChannel]:
    """Provide an unconnected player after the integration has been set up."""
    from homeassistant.components.mobile_app.media_player import MobileAppMediaPlayer  # noqa: PLC0415

    webhook_id = create_registrations[0]["webhook_id"]
    entry = hass.data[DOMAIN][DATA_CONFIG_ENTRIES][webhook_id]
    channel: NativeAudioChannel = entry.runtime_data
    player = MobileAppMediaPlayer(entry, channel)
    player.hass = hass
    return player, channel


async def test_command_requires_execution_ack(
    channel: NativeAudioChannel, native_state: dict[str, Any]
) -> None:
    """Delivery alone never changes state or completes a command."""
    task = asyncio.create_task(channel.command("select", {"item_id": "entry-257"}))
    await asyncio.sleep(0)
    event = channel.connection.send_message.call_args.args[0]["event"]
    assert event["type"] == "select"
    assert event["session_id"] == "native-session"
    assert event["expected_revision"] == 1
    assert event["payload"] == {"item_id": "entry-257"}
    assert not task.done()
    assert channel.state["current_item"]["id"] == "entry-1"
    native_state["sequence"] = 2
    native_state["current_item"] = {"id": "entry-257", "title": "White noise 257"}
    assert channel.complete(event["command_id"], native_state, None)
    assert (await task)["current_item"]["id"] == "entry-257"
    assert not channel.complete(event["command_id"], native_state, None)


async def test_ack_can_precede_newer_heartbeat_in_native_time(
    channel: NativeAudioChannel, native_state: dict[str, Any]
) -> None:
    """A delayed ACK resolves execution without regressing a newer heartbeat."""
    task = asyncio.create_task(channel.command("pause"))
    await asyncio.sleep(0)
    command_id = channel.connection.send_message.call_args.args[0]["event"][
        "command_id"
    ]
    newer = {**native_state, "sequence": 3, "position": 8}
    channel.update(newer)
    assert channel.complete(command_id, {**native_state, "sequence": 2}, None)
    await task
    assert channel.state == newer


async def test_timeout_and_disconnect_are_explicit(channel: NativeAudioChannel) -> None:
    """Unreachable or disconnected devices do not report optimistic success."""
    with (
        patch("homeassistant.components.mobile_app.native_audio.COMMAND_TIMEOUT", 0.01),
        pytest.raises(HomeAssistantError, match="execution unconfirmed"),
    ):
        await channel.command("next")
    assert channel.state is None
    with pytest.raises(HomeAssistantError, match="unavailable"):
        await channel.command("resume")


async def test_disconnect_fails_inflight_and_pending_is_bounded(
    channel: NativeAudioChannel,
) -> None:
    """Only one unacknowledged operation may exist on a device."""
    task = asyncio.create_task(channel.command("next"))
    await asyncio.sleep(0)
    with pytest.raises(HomeAssistantError, match="already pending"):
        await channel.command("previous")
    channel.disconnect()
    with pytest.raises(HomeAssistantError, match="disconnected"):
        await task


async def test_failed_execution_and_ended_authorization(
    channel: NativeAudioChannel, native_state: dict[str, Any]
) -> None:
    """Native failure rejects the service, and a stopped session cannot revive."""
    task = asyncio.create_task(channel.command("next"))
    await asyncio.sleep(0)
    command_id = channel.connection.send_message.call_args.args[0]["event"][
        "command_id"
    ]
    assert channel.complete(command_id, native_state, "resource_required")
    with pytest.raises(HomeAssistantError, match="resource_required"):
        await task
    channel.update({**native_state, "sequence": 2, "session_id": None})
    with pytest.raises(HomeAssistantError, match="authorization ended"):
        channel.update({**native_state, "sequence": 3})


async def test_ordinary_user_owns_only_its_registration(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    create_registrations: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """Subscription needs registration ownership, not administrator privileges."""
    user = MockUser(
        groups=[await hass.auth.async_get_group(GROUP_ID_USER)]
    ).add_to_hass(hass)
    assert not user.is_admin
    refresh = await hass.auth.async_create_refresh_token(user, "https://example.com")
    client = await hass_ws_client(
        hass, access_token=hass.auth.async_create_access_token(refresh)
    )
    webhook_id = create_registrations[0]["webhook_id"]
    request = {
        "type": "mobile_app/native_audio_channel",
        "version": 1,
        "webhook_id": webhook_id,
        "session_id": "native-session",
    }
    await client.send_json({"id": 1, **request})
    assert (await client.receive_json())["error"]["code"] == "unauthorized"
    entry = hass.data[DOMAIN][DATA_CONFIG_ENTRIES][webhook_id]
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "user_id": user.id}
    )
    await client.send_json({"id": 2, **request})
    assert (await client.receive_json())["success"]
    assert (await client.receive_json())["event"]["type"] == "ready"
    await client.close()


def test_state_session_and_metadata_validation(
    channel: NativeAudioChannel, native_state: dict[str, Any]
) -> None:
    """State cannot replace authorization or carry media credentials."""
    with pytest.raises(HomeAssistantError, match="session changed"):
        channel.update({**native_state, "session_id": "another-session"})
    unsafe = deepcopy(native_state)
    unsafe["current_item"]["resource"] = {"url": "https://media.example/private"}
    with pytest.raises(probatio.Invalid):
        STATE_SCHEMA(unsafe)
    with pytest.raises(probatio.Invalid):
        STATE_SCHEMA({**native_state, "position": math.nan})


async def test_stale_lease_cannot_be_used_between_expiry_checks(
    channel: NativeAudioChannel, native_state: dict[str, Any]
) -> None:
    """Availability is checked at send time, not just by the expiry timer."""
    channel.updated_at = dt_util.utcnow() - timedelta(seconds=31)
    with pytest.raises(HomeAssistantError, match="unavailable"):
        await channel.command("next")
    channel._expire(dt_util.utcnow())
    with pytest.raises(HomeAssistantError, match="Stale"):
        channel.update({**native_state, "sequence": 0})


@pytest.mark.parametrize(
    ("version", "resolved_url", "expected_resource"),
    [
        (
            2,
            "https://media.example/track.mp3",
            {"url": "https://media.example/track.mp3", "mime_type": "audio/mpeg"},
        ),
        (
            2,
            "/media/local/track.mp3",
            {
                "server_path": "/media/local/track.mp3?authSig=test",
                "mime_type": "audio/mpeg",
            },
        ),
        (
            1,
            "/media/local/track.mp3",
            {
                "url": "http://ha.example:8123/media/local/track.mp3?authSig=test",
                "mime_type": "audio/mpeg",
            },
        ),
    ],
)
async def test_play_media_service_starts_media_from_an_idle_session(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    create_registrations: tuple[dict[str, Any], dict[str, Any]],
    version: int,
    resolved_url: str,
    expected_resource: dict[str, str],
) -> None:
    """A standard media-source selection starts playback without a queued item."""
    webhook_id = create_registrations[0]["webhook_id"]
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "mobile_app/native_audio_channel",
            "version": version,
            "webhook_id": webhook_id,
            "session_id": "idle-session",
        }
    )
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]
    idle_state = {
        "session_id": "idle-session",
        "sequence": 1,
        "queue_revision": 1,
        "queue_length": 0,
        "state": "idle",
        "position": 0,
        "volume": 0.5,
        "can_next": False,
        "can_previous": False,
    }
    await client.send_json(
        {
            "id": 2,
            "type": "mobile_app/native_audio_state",
            "webhook_id": webhook_id,
            "channel_id": ready["channel_id"],
            "state": idle_state,
        }
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    player = hass.states.async_all("media_player")[0]
    media_source_id = "media-source://media_source/local/track.mp3"
    hass.config.internal_url = "http://ha.example:8123"
    resolved = MagicMock(
        url=resolved_url,
        mime_type="audio/mpeg",
    )
    with (
        patch(
            "homeassistant.components.mobile_app.media_player.media_source.async_resolve_media",
            new=AsyncMock(return_value=resolved),
        ) as resolve_media,
        patch(
            "homeassistant.components.media_player.browse_media.async_sign_path",
            return_value="/media/local/track.mp3?authSig=test",
        ),
    ):
        play = asyncio.create_task(
            hass.services.async_call(
                "media_player",
                "play_media",
                {
                    "entity_id": player.entity_id,
                    "media_content_type": "music",
                    "media_content_id": media_source_id,
                },
                blocking=True,
            )
        )
        command = (await client.receive_json())["event"]
        item = command["payload"]["item"]
        assert command["type"] == "play_media"
        assert item["title"] == "track.mp3"
        assert item["resource"] == expected_resource
        resolve_media.assert_awaited_once_with(hass, media_source_id, player.entity_id)
        playing_state = {
            **idle_state,
            "sequence": 2,
            "queue_revision": 2,
            "queue_length": 1,
            "state": "playing",
            "current_item": {"id": item["id"], "title": item["title"]},
        }
        await client.send_json(
            {
                "id": 3,
                "type": "mobile_app/native_audio_result",
                "webhook_id": webhook_id,
                "channel_id": ready["channel_id"],
                "command_id": command["command_id"],
                "success": True,
                "state": playing_state,
            }
        )
        assert (await client.receive_json())["success"]
        await play
    await hass.async_block_till_done()
    assert hass.states.get(player.entity_id).state == "playing"
    assert hass.states.get(player.entity_id).attributes["media_title"] == "track.mp3"
    await client.close()


async def test_websocket_opt_in_and_socket_ownership(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    create_registrations: tuple[dict[str, Any], dict[str, Any]],
    native_state: dict[str, Any],
) -> None:
    """Only the registered socket can publish and enable the device entity."""
    webhook_id = create_registrations[0]["webhook_id"]
    channel = hass.data[DOMAIN][DATA_NATIVE_AUDIO][webhook_id]
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "mobile_app/native_audio_channel",
            "version": 1,
            "webhook_id": webhook_id,
            "session_id": "native-session",
        }
    )
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]
    await client.send_json(
        {
            "id": 2,
            "type": "mobile_app/native_audio_state",
            "webhook_id": webhook_id,
            "channel_id": ready["channel_id"],
            "state": native_state,
        }
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    players = hass.states.async_all("media_player")
    assert len(players) == 1
    assert players[0].attributes["media_content_id"] == "entry-1"
    assert players[0].attributes["media_content_type"] == "queue_item"
    entry = hass.data[DOMAIN][DATA_CONFIG_ENTRIES][webhook_id]
    assert players[0].attributes["friendly_name"] == entry.data["device_name"]
    assert not hass.services.has_service(DOMAIN, "native_audio_command")
    player = hass.data["media_player"].get_entity(players[0].entity_id)
    assert not player.supported_features & MediaPlayerEntityFeature.BROWSE_MEDIA
    assert not player.supported_features & MediaPlayerEntityFeature.SEARCH_MEDIA
    assert await async_setup_component(hass, "media_source", {})
    await hass.async_block_till_done()
    assert player.supported_features & MediaPlayerEntityFeature.BROWSE_MEDIA
    assert player.supported_features & MediaPlayerEntityFeature.SEARCH_MEDIA
    assert (
        hass.states.get(players[0].entity_id).attributes["supported_features"]
        & MediaPlayerEntityFeature.SEARCH_MEDIA
    )

    audio_item = BrowseMedia(
        media_class=MediaClass.TRACK,
        media_content_id="audio",
        media_content_type="audio/mpeg",
        title="Audio track",
        can_play=True,
        can_expand=False,
    )
    image_item = BrowseMedia(
        media_class=MediaClass.IMAGE,
        media_content_id="image",
        media_content_type="image/jpeg",
        title="Image",
        can_play=True,
        can_expand=False,
    )
    sources = BrowseMedia(
        media_class=MediaClass.DIRECTORY,
        media_content_id="root",
        media_content_type="media_source",
        title="Media sources",
        can_play=False,
        can_expand=True,
    )
    with patch(
        "homeassistant.components.mobile_app.media_player.media_source.async_browse_media",
        new=AsyncMock(return_value=sources),
    ) as browse_media:
        await client.send_json(
            {
                "id": 3,
                "type": "media_player/browse_media",
                "entity_id": players[0].entity_id,
                "media_content_type": "music",
                "media_content_id": "media-source://",
            }
        )
        assert (await client.receive_json())["success"]
        browse_media.assert_awaited_once()
        assert browse_media.await_args.args == (hass, "media-source://")
        content_filter = browse_media.await_args.kwargs["content_filter"]
        assert content_filter(audio_item)
        assert not content_filter(image_item)

    search_results = SearchMedia(result=[audio_item, image_item])
    with patch(
        "homeassistant.components.mobile_app.media_player.media_source.async_search_media",
        new=AsyncMock(return_value=search_results),
    ) as search_media:
        await client.send_json(
            {
                "id": 4,
                "type": "media_player/search_media",
                "entity_id": players[0].entity_id,
                "search_query": "track",
            }
        )
        search_response = await client.receive_json()
        assert search_response["success"]
        assert [item["title"] for item in search_response["result"]["result"]] == [
            "Audio track"
        ]
        search_media.assert_awaited_once()
        assert search_media.await_args.args[1] is None

    service = asyncio.create_task(
        hass.services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": players[0].entity_id,
                "media_content_type": "queue_item",
                "media_content_id": "entry-257",
            },
            blocking=True,
        )
    )
    command = (await client.receive_json())["event"]
    assert command["type"] == "select"
    assert command["payload"] == {"item_id": "entry-257"}
    assert not service.done()
    assert (
        hass.states.get(players[0].entity_id).attributes["media_content_id"]
        == "entry-1"
    )
    selected_state = {
        **native_state,
        "sequence": 2,
        "current_item": {"id": "entry-257", "title": "White noise 257"},
    }
    await client.send_json(
        {
            "id": 5,
            "type": "mobile_app/native_audio_result",
            "webhook_id": webhook_id,
            "channel_id": ready["channel_id"],
            "command_id": command["command_id"],
            "success": True,
            "state": selected_state,
        }
    )
    response = await client.receive_json()
    assert response["success"], response
    await service
    await hass.async_block_till_done()
    assert (
        hass.states.get(players[0].entity_id).attributes["media_content_id"]
        == "entry-257"
    )
    pause = asyncio.create_task(
        hass.services.async_call(
            "media_player",
            "media_pause",
            {"entity_id": players[0].entity_id},
            blocking=True,
        )
    )
    pause_command = (await client.receive_json())["event"]
    assert pause_command["type"] == "pause"
    assert not pause.done()
    paused_state = {
        **selected_state,
        "sequence": 3,
        "state": "paused",
    }
    await client.send_json(
        {
            "id": 6,
            "type": "mobile_app/native_audio_result",
            "webhook_id": webhook_id,
            "channel_id": ready["channel_id"],
            "command_id": pause_command["command_id"],
            "success": True,
            "state": paused_state,
        }
    )
    assert (await client.receive_json())["success"]
    await pause
    await hass.async_block_till_done()
    assert hass.states.get(players[0].entity_id).state == "paused"
    other_socket = await hass_ws_client(hass)
    await other_socket.send_json(
        {
            "id": 1,
            "type": "mobile_app/native_audio_state",
            "webhook_id": webhook_id,
            "channel_id": ready["channel_id"],
            "state": native_state,
        }
    )
    assert (await other_socket.receive_json())["error"]["code"] == "invalid_channel"
    assert channel.state["current_item"]["id"] == "entry-257"
    await client.send_json(
        {
            "id": 7,
            "type": "mobile_app/native_audio_state",
            "webhook_id": webhook_id,
            "channel_id": ready["channel_id"],
            "state": {**paused_state, "session_id": None, "sequence": 4},
        }
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert hass.states.get(players[0].entity_id).state == STATE_UNAVAILABLE
    await client.close()
    await hass.async_block_till_done()
    assert hass.states.get(players[0].entity_id).state == "unavailable"


async def test_player_control_commands(
    native_player: tuple[MediaPlayerEntity, NativeAudioChannel],
) -> None:
    """Forward media player controls to the native audio session."""
    player, channel = native_player
    command = AsyncMock()

    with patch.object(channel, "command", new=command):
        await player.async_media_play()
        await player.async_media_pause()
        await player.async_media_stop()
        await player.async_media_next_track()
        await player.async_media_previous_track()
        await player.async_media_seek(12.5)
        await player.async_set_volume_level(0.7)

    assert command.await_args_list == [
        call("resume"),
        call("pause"),
        call("stop"),
        call("next"),
        call("previous"),
        call("seek", {"position": 12.5}),
        call("volume", {"volume": 0.7}),
    ]


@pytest.mark.parametrize(
    ("media_type", "media_id", "expected_mime_type", "expected_title"),
    [
        (
            "url",
            "https://media.example/track%20one.mp3",
            "audio/mpeg",
            "track one.mp3",
        ),
        (
            "audio/aac",
            "https://media.example/track.aac",
            "audio/aac",
            "track.aac",
        ),
        (
            "application/vnd.apple.mpegurl",
            "https://media.example/stream",
            "application/vnd.apple.mpegurl",
            "stream",
        ),
        (
            "application/x-mpegurl",
            "https://media.example/stream",
            "application/x-mpegurl",
            "stream",
        ),
    ],
)
async def test_play_media_direct_url(
    native_player: tuple[MediaPlayerEntity, NativeAudioChannel],
    media_type: str,
    media_id: str,
    expected_mime_type: str,
    expected_title: str,
) -> None:
    """Play a direct audio URL with an inferred or explicit MIME type."""
    player, channel = native_player
    command = AsyncMock()

    with patch.object(channel, "command", new=command):
        await player.async_play_media(media_type, media_id)

    command.assert_awaited_once()
    command_type, payload = command.await_args.args
    assert command_type == "play_media"
    assert payload["item"]["title"] == expected_title
    assert payload["item"]["resource"] == {
        "url": media_id,
        "mime_type": expected_mime_type,
    }


@pytest.mark.parametrize(
    ("media_type", "media_id", "kwargs", "message"),
    [
        (
            "music",
            "https://media.example/track.mp3",
            {"enqueue": "add"},
            "replacing the current media",
        ),
        (
            "video",
            "https://media.example/track.mp4",
            {},
            "only supports audio media",
        ),
        (
            "audio/mpeg",
            "https://media.example/track.mp3#fragment",
            {},
            "valid HTTP media URL",
        ),
        (
            "url",
            "https://media.example/document.pdf",
            {},
            "only supports audio media",
        ),
        ("url", "", {}, "valid HTTP media URL"),
    ],
)
async def test_play_media_rejects_unsupported_inputs(
    native_player: tuple[MediaPlayerEntity, NativeAudioChannel],
    media_type: str,
    media_id: str,
    kwargs: dict[str, str],
    message: str,
) -> None:
    """Reject unsupported enqueue modes, URLs, and media types."""
    player, channel = native_player
    command = AsyncMock()

    with (
        patch.object(channel, "command", new=command),
        pytest.raises(ServiceValidationError, match=message),
    ):
        await player.async_play_media(media_type, media_id, **kwargs)

    command.assert_not_awaited()


@pytest.mark.parametrize(
    ("requested_classes", "expected_classes"),
    [
        (None, {MediaClass.MUSIC, MediaClass.TRACK, MediaClass.DIRECTORY}),
        ([MediaClass.MUSIC, MediaClass.IMAGE], {MediaClass.MUSIC}),
        ([MediaClass.DIRECTORY], {MediaClass.DIRECTORY}),
        (
            [MediaClass.MUSIC, MediaClass.DIRECTORY],
            {MediaClass.MUSIC, MediaClass.DIRECTORY},
        ),
    ],
)
async def test_search_filters_audio_before_querying_source(
    native_player: tuple[MediaPlayerEntity, NativeAudioChannel],
    requested_classes: list[MediaClass] | None,
    expected_classes: set[MediaClass],
) -> None:
    """The source receives audio classes before its result limit is applied."""
    player, _ = native_player
    query = SearchMediaQuery(
        search_query="track", media_filter_classes=requested_classes
    )
    with patch(
        "homeassistant.components.mobile_app.media_player.media_source.async_search_media",
        new=AsyncMock(return_value=SearchMedia(result=[])),
    ) as search:
        await player.async_search_media(query)
    forwarded = search.await_args.args[2]
    assert expected_classes <= set(forwarded.media_filter_classes)
    assert MediaClass.IMAGE not in forwarded.media_filter_classes


@pytest.mark.parametrize(
    ("filter_classes", "expected_titles"),
    [
        ([MediaClass.DIRECTORY], ["track_album"]),
        (
            [MediaClass.MUSIC, MediaClass.DIRECTORY],
            ["track_album", "track_audio.mp3"],
        ),
    ],
)
async def test_search_supports_directory_class_filter(
    hass: HomeAssistant,
    native_player: tuple[MediaPlayerEntity, NativeAudioChannel],
    tmp_path: Path,
    filter_classes: list[MediaClass],
    expected_titles: list[str],
) -> None:
    """Explicit directory filters keep matching Local Media folders searchable."""
    album = tmp_path / "track_album"
    album.mkdir()
    (tmp_path / "track_audio.mp3").touch()
    await async_process_ha_core_config(hass, {"media_dirs": {"local": str(tmp_path)}})
    assert await async_setup_component(hass, "media_source", {})
    player, _ = native_player

    result = await player.async_search_media(
        SearchMediaQuery(
            search_query="track",
            media_content_id="media-source://media_source",
            media_filter_classes=filter_classes,
        )
    )

    assert [item.title for item in result.result] == expected_titles


@pytest.mark.parametrize(
    ("filter_classes", "expected_titles"),
    [
        ([MediaClass.DIRECTORY], ["album"]),
        ([MediaClass.MUSIC, MediaClass.DIRECTORY], ["album", "station"]),
    ],
)
async def test_search_enforces_filter_classes_when_source_ignores_them(
    native_player: tuple[MediaPlayerEntity, NativeAudioChannel],
    filter_classes: list[MediaClass],
    expected_titles: list[str],
) -> None:
    """Keep sources that ignore the requested media classes from leaking results."""
    player, _ = native_player
    result = SearchMedia(
        result=[
            BrowseMedia(
                media_class=MediaClass.DIRECTORY,
                media_content_id="album",
                media_content_type="",
                title="album",
                can_play=False,
                can_expand=True,
            ),
            BrowseMedia(
                media_class=MediaClass.MUSIC,
                media_content_id="station",
                media_content_type="audio",
                title="station",
                can_play=True,
                can_expand=False,
            ),
        ]
    )
    query = SearchMediaQuery(search_query="music", media_filter_classes=filter_classes)
    with patch(
        "homeassistant.components.mobile_app.media_player.media_source.async_search_media",
        return_value=result,
    ):
        filtered = await player.async_search_media(query)

    assert [item.title for item in filtered.result] == expected_titles


async def test_search_non_audio_filter_does_not_query_source(
    native_player: tuple[MediaPlayerEntity, NativeAudioChannel],
) -> None:
    """A non-audio class filter cannot be represented as an empty source filter."""
    player, _ = native_player
    query = SearchMediaQuery(
        search_query="track", media_filter_classes=[MediaClass.IMAGE]
    )
    with patch(
        "homeassistant.components.mobile_app.media_player.media_source.async_search_media",
        new=AsyncMock(),
    ) as search:
        result = await player.async_search_media(query)
    assert not result.result
    search.assert_not_awaited()


async def test_search_audio_after_local_media_limit(
    hass: HomeAssistant,
    native_player: tuple[MediaPlayerEntity, NativeAudioChannel],
    tmp_path: Path,
) -> None:
    """Non-audio results cannot exhaust Local Media's result limit."""
    images = [tmp_path / f"track_{index}.jpg" for index in range(101)]
    album = tmp_path / "track_album"
    album.mkdir()
    audio = tmp_path / "track_audio.mp3"
    for path in (*images, audio):
        path.touch()
    await async_process_ha_core_config(hass, {"media_dirs": {"local": str(tmp_path)}})
    assert await async_setup_component(hass, "media_source", {})
    player, _ = native_player
    with patch.object(Path, "rglob", return_value=iter([*images, album, audio])):
        result = await player.async_search_media(
            SearchMediaQuery(
                search_query="track", media_content_id="media-source://media_source"
            )
        )
    assert [item.title for item in result.result] == ["track_album", "track_audio.mp3"]


async def test_channel_replacement_removes_old_subscription(
    hass: HomeAssistant,
) -> None:
    """Replacing or unloading a channel removes its WebSocket subscription."""
    channel = NativeAudioChannel(hass)
    connection = MagicMock()
    connection.subscriptions = {1: lambda: None}
    channel.connect(connection, 1, "first")
    connection.subscriptions[2] = lambda: None
    channel.connect(connection, 2, "second")
    assert 1 not in connection.subscriptions
    channel.disconnect()
    assert 2 not in connection.subscriptions


async def test_reauthorizing_on_socket_removes_old_subscription(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    create_registrations: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """Old subscription IDs cannot affect a newly authorized channel."""
    webhook_id = create_registrations[0]["webhook_id"]
    client = await hass_ws_client(hass)
    request = {
        "type": "mobile_app/native_audio_channel",
        "version": 1,
        "webhook_id": webhook_id,
        "session_id": "native-session",
    }
    for message_id in (1, 2):
        await client.send_json({"id": message_id, **request})
        assert (await client.receive_json())["success"]
        assert (await client.receive_json())["event"]["type"] == "ready"
    await client.send_json({"id": 3, "type": "unsubscribe_events", "subscription": 1})
    assert (await client.receive_json())["error"]["code"] == "not_found"
    await client.send_json({"id": 4, "type": "unsubscribe_events", "subscription": 2})
    assert (await client.receive_json())["success"]
    await client.close()
