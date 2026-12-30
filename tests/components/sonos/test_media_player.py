"""Tests for the Sonos Media Player platform."""

from collections.abc import Callable, Coroutine, Generator
import logging
import threading
from typing import Any
from unittest.mock import MagicMock, _Call, call, patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from soco.data_structures import (
    DidlAudioBroadcast,
    DidlAudioLineIn,
    DidlPlaylistContainer,
    SearchResult,
)
from soco.exceptions import SoCoException, SoCoUPnPException
from sonos_websocket.exception import SonosWebsocketError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerEnqueue,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    RepeatMode,
)
from homeassistant.components.media_source import PlayMedia
from homeassistant.components.sonos.const import (
    ATTR_QUEUE_POSITION,
    DOMAIN,
    MEDIA_TYPE_DIRECTORY,
    SCAN_INTERVAL,
    SONOS_VANISHED,
    SOURCE_LINEIN,
    SOURCE_TV,
)
from homeassistant.components.sonos.media_player import (
    LONG_SERVICE_TIMEOUT,
    VOLUME_INCREMENT,
)
from homeassistant.components.sonos.services import SonosService, SonosServiceArgument
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_UNAVAILABLE, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    CONNECTION_UPNP,
    DeviceRegistry,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    MockMusicServiceItem,
    MockSoCo,
    SoCoMockFactory,
    SonosMockEvent,
    group_speakers,
)


@pytest.fixture(autouse=True)
def mock_token() -> Generator[MagicMock]:
    """Mock token generator."""
    with patch("secrets.token_hex", return_value="123456789") as token:
        yield token


async def test_device_registry(
    hass: HomeAssistant, device_registry: DeviceRegistry, async_autosetup_sonos, soco
) -> None:
    """Test sonos device registered in the device registry."""
    reg_device = device_registry.async_get_device_by_identifier(
        ("sonos", "RINCON_test"), hass.config_entries.async_entries("sonos")[0].entry_id
    )
    assert reg_device is not None
    assert reg_device.model == "Model Name"
    assert reg_device.model_id == "S12"
    assert reg_device.sw_version == "13.1"
    assert reg_device.connections == {
        (CONNECTION_NETWORK_MAC, "00:11:22:33:44:55"),
        (CONNECTION_UPNP, "uuid:RINCON_test"),
    }
    assert reg_device.manufacturer == "Sonos"
    assert reg_device.name == "Zone A"
    # Default device provides battery info, area should not be suggested
    assert reg_device.area_id is None


async def test_device_registry_not_portable(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: DeviceRegistry,
    async_setup_sonos,
    soco,
) -> None:
    """Test non-portable sonos device has area suggested."""
    soco.get_battery_info.return_value = {}
    await async_setup_sonos()

    reg_device = device_registry.async_get_device_by_identifier(
        ("sonos", "RINCON_test"), hass.config_entries.async_entries("sonos")[0].entry_id
    )
    assert reg_device is not None
    assert reg_device.area_id == area_registry.async_get_area_by_name("Zone A").id


async def test_entity_basic(
    hass: HomeAssistant,
    async_autosetup_sonos,
    discover,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test basic state and attributes."""
    entity_id = "media_player.zone_a"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry == snapshot(name=f"{entity_entry.entity_id}-entry")
    state = hass.states.get(entity_entry.entity_id)
    assert state == snapshot(name=f"{entity_entry.entity_id}-state")


@pytest.mark.parametrize(
    ("media_content_type", "media_content_id", "enqueue", "test_result"),
    [
        (
            "artist",
            "A:ALBUMARTIST/Beatles",
            MediaPlayerEnqueue.REPLACE,
            {
                "title": "All",
                "item_id": "A:ALBUMARTIST/Beatles/",
                "clear_queue": 1,
                "position": None,
                "play": 1,
                "expected_play_args": [0],
            },
        ),
        (
            "genre",
            "A:GENRE/Classic%20Rock",
            MediaPlayerEnqueue.ADD,
            {
                "title": "All",
                "item_id": "A:GENRE/Classic%20Rock/",
                "clear_queue": 0,
                "position": None,
                "play": 0,
            },
        ),
        (
            "album",
            "A:ALBUM/Abbey%20Road",
            MediaPlayerEnqueue.NEXT,
            {
                "title": "Abbey Road",
                "item_id": "A:ALBUM/Abbey%20Road",
                "clear_queue": 0,
                "position": 1,
                "play": 0,
            },
        ),
        (
            "composer",
            "A:COMPOSER/Carlos%20Santana",
            MediaPlayerEnqueue.PLAY,
            {
                "title": "All",
                "item_id": "A:COMPOSER/Carlos%20Santana/",
                "clear_queue": 0,
                "position": 1,
                "play": 1,
                "expected_play_args": [9],
            },
        ),
        (
            "artist",
            "A:ALBUMARTIST/Beatles/Abbey%20Road",
            MediaPlayerEnqueue.REPLACE,
            {
                "title": "Abbey Road",
                "item_id": "A:ALBUMARTIST/Beatles/Abbey%20Road",
                "clear_queue": 1,
                "position": None,
                "play": 1,
                "expected_play_args": [0],
            },
        ),
        (
            MEDIA_TYPE_DIRECTORY,
            "S://192.168.1.1/music/elton%20john",
            MediaPlayerEnqueue.REPLACE,
            {
                "title": None,
                "item_id": "S://192.168.1.1/music/elton%20john",
                "clear_queue": 1,
                "position": None,
                "play": 1,
                "expected_play_args": [0],
            },
        ),
    ],
)
async def test_play_media_library(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    media_content_type,
    media_content_id,
    enqueue,
    test_result,
) -> None:
    """Test playing local library with a variety of options."""
    sock_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: media_content_type,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_content_id,
            MediaPlayerServiceArgument.ENQUEUE: enqueue,
        },
        blocking=True,
    )
    assert sock_mock.clear_queue.call_count == test_result["clear_queue"]
    assert sock_mock.add_to_queue.call_count == 1
    assert (
        sock_mock.add_to_queue.call_args_list[0].args[0].title == test_result["title"]
    )
    assert (
        sock_mock.add_to_queue.call_args_list[0].args[0].item_id
        == test_result["item_id"]
    )
    assert (
        sock_mock.add_to_queue.call_args_list[0].kwargs.get("position")
        == test_result["position"]
    )

    assert (
        sock_mock.add_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert sock_mock.play_from_queue.call_count == test_result["play"]
    actual_play_args = [
        call.args[0] for call in sock_mock.play_from_queue.call_args_list
    ]
    assert actual_play_args == test_result.get("expected_play_args", [])


@pytest.mark.parametrize(
    ("media_content_type", "media_content_id", "message"),
    [
        (
            "artist",
            "A:ALBUM/UnknowAlbum",
            "Could not find media in library: A:ALBUM/UnknowAlbum",
        ),
        (
            "UnknownContent",
            "A:ALBUM/UnknowAlbum",
            "Sonos does not support media content type: UnknownContent",
        ),
        (
            MEDIA_TYPE_DIRECTORY,
            "S://192.168.1.1/music/error",
            "Could not find media in library: S://192.168.1.1/music/error",
        ),
    ],
)
async def test_play_media_library_content_error(
    hass: HomeAssistant,
    async_autosetup_sonos,
    media_content_type,
    media_content_id,
    message,
) -> None:
    """Test playing local library errors on content and content type."""
    with pytest.raises(
        ServiceValidationError,
        match=message,
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: media_content_type,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_content_id,
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    ("error", "translation_key", "translation_placeholders"),
    [
        pytest.param(
            OSError("Network down"),
            "call_failed",
            {
                "target": "media_player.zone_a",
                "error": "Network down",
            },
            id="generic-error",
        ),
        pytest.param(
            SoCoUPnPException("UPnP Error 701 received", "701", ""),
            "upnp_call_failed",
            {
                "target": "media_player.zone_a",
                "error": "UPnP Error 701 received",
                "error_code": "701",
            },
            id="upnp-error",
        ),
        pytest.param(
            SoCoUPnPException("UPnP Error 800 received", "800", ""),
            "upnp_call_failed_music_service_unavailable",
            {
                "target": "media_player.zone_a",
                "error": "UPnP Error 800 received",
                "error_code": "800",
            },
            id="upnp-error-800-music-service-unavailable",
        ),
    ],
)
async def test_play_media_error_translation(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    error: Exception,
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> None:
    """Test play_media surfaces translated error details for failures."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    soco_mock.play_uri.side_effect = error

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "track",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _track_url,
                MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.REPLACE,
            },
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    assert err.value.translation_placeholders == translation_placeholders


_track_url = "S://192.168.42.100/music/iTunes/The%20Beatles/A%20Hard%20Day%2fs%I%20Should%20Have%20Known%20Better.mp3"


async def test_play_media_lib_track_play(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
) -> None:
    """Tests playing media track with enqueue mode play."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "track",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _track_url,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.PLAY,
        },
        blocking=True,
    )
    assert soco_mock.add_uri_to_queue.call_count == 1
    assert soco_mock.add_uri_to_queue.call_args_list[0].args[0] == _track_url
    assert soco_mock.add_uri_to_queue.call_args_list[0].kwargs["position"] == 1
    assert (
        soco_mock.add_uri_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert soco_mock.play_from_queue.call_count == 1
    assert soco_mock.play_from_queue.call_args_list[0].args[0] == 9


async def test_play_media_lib_track_next(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
) -> None:
    """Tests playing media track with enqueue mode next."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "track",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _track_url,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.NEXT,
        },
        blocking=True,
    )
    assert soco_mock.add_uri_to_queue.call_count == 1
    assert soco_mock.add_uri_to_queue.call_args_list[0].args[0] == _track_url
    assert soco_mock.add_uri_to_queue.call_args_list[0].kwargs["position"] == 1
    assert (
        soco_mock.add_uri_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert soco_mock.play_from_queue.call_count == 0


async def test_play_media_lib_track_replace(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
) -> None:
    """Tests playing media track with enqueue mode replace."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "track",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _track_url,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.REPLACE,
        },
        blocking=True,
    )
    assert soco_mock.play_uri.call_count == 1
    assert soco_mock.play_uri.call_args_list[0].args[0] == _track_url
    assert soco_mock.play_uri.call_args_list[0].kwargs["force_radio"] is False


async def test_play_media_lib_track_add(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
) -> None:
    """Tests playing media track with enqueue mode add."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "track",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _track_url,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.ADD,
        },
        blocking=True,
    )
    assert soco_mock.add_uri_to_queue.call_count == 1
    assert soco_mock.add_uri_to_queue.call_args_list[0].args[0] == _track_url
    assert (
        soco_mock.add_uri_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert soco_mock.play_from_queue.call_count == 0


@pytest.mark.parametrize(
    (
        "enqueue",
        "expected_play_uri_calls",
        "expected_add_uri_calls",
        "expected_play_from_queue_calls",
    ),
    [
        pytest.param(
            MediaPlayerEnqueue.REPLACE,
            [
                call(
                    "http://example.com/audio/stream",
                    force_radio=False,
                    mime_type="audio/mpeg",
                )
            ],
            [],
            [],
            id="replace",
        ),
        pytest.param(
            MediaPlayerEnqueue.ADD,
            [],
            [
                call(
                    "http://example.com/audio/stream",
                    timeout=LONG_SERVICE_TIMEOUT,
                    mime_type="audio/mpeg",
                )
            ],
            [],
            id="add",
        ),
        pytest.param(
            MediaPlayerEnqueue.NEXT,
            [],
            [
                call(
                    "http://example.com/audio/stream",
                    position=1,
                    timeout=LONG_SERVICE_TIMEOUT,
                    mime_type="audio/mpeg",
                )
            ],
            [],
            id="next",
        ),
        pytest.param(
            MediaPlayerEnqueue.PLAY,
            [],
            [
                call(
                    "http://example.com/audio/stream",
                    position=1,
                    timeout=LONG_SERVICE_TIMEOUT,
                    mime_type="audio/mpeg",
                )
            ],
            [call(9)],
            id="play",
        ),
    ],
)
@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_play_media_source_passes_mime_type(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    enqueue: MediaPlayerEnqueue,
    expected_play_uri_calls: list[Any],
    expected_add_uri_calls: list[Any],
    expected_play_from_queue_calls: list[Any],
) -> None:
    """Test media source MIME type is passed to SoCo."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")

    with patch(
        "homeassistant.components.sonos.media_player.media_source.async_resolve_media",
        return_value=PlayMedia(
            url="http://example.com/audio/stream", mime_type="audio/mpeg"
        ),
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "media-source://test/audio",
                MediaPlayerServiceArgument.ENQUEUE: enqueue,
            },
            blocking=True,
        )

    assert soco_mock.play_uri.call_args_list == expected_play_uri_calls
    assert soco_mock.add_uri_to_queue.call_args_list == expected_add_uri_calls
    assert soco_mock.play_from_queue.call_args_list == expected_play_from_queue_calls


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_play_radio_media_source_does_not_pass_mime_type(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
) -> None:
    """Test radio media source MIME type is not passed to SoCo."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")

    with patch(
        "homeassistant.components.sonos.media_player.media_source.async_resolve_media",
        return_value=PlayMedia(
            url="http://example.com/audio/stream", mime_type="audio/mpeg"
        ),
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "media-source://radio_browser/station",
            },
            blocking=True,
        )

    soco_mock.play_uri.assert_called_once_with(
        "http://example.com/audio/stream", force_radio=True
    )


_share_link: str = "spotify:playlist:abcdefghij0123456789XY"
_share_link_title: str = "playlist title"


async def test_play_media_share_link_add(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco_sharelink,
) -> None:
    """Tests playing a share link with enqueue option add."""
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "playlist",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _share_link,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.ADD,
            MediaPlayerServiceArgument.EXTRA: {"title": _share_link_title},
        },
        blocking=True,
    )
    assert soco_sharelink.add_share_link_to_queue.call_count == 1
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].args[0] == _share_link
    )
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].kwargs["dc_title"]
        == _share_link_title
    )


@pytest.mark.usefixtures("soco_factory", "async_autosetup_sonos")
async def test_play_media_spotify_media_browser_url(
    hass: HomeAssistant, soco_sharelink: MagicMock
) -> None:
    """Tests playing a Spotify media browser URL when Spotify is set up."""
    hass.config.components.add("spotify")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "spotify://playlist",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: f"spotify://01J5TX5A0FF6G5V0QJX6HBC94T/{_share_link}",
        },
        blocking=True,
    )
    assert soco_sharelink.add_share_link_to_queue.call_count == 1
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].args[0] == _share_link
    )


async def test_play_media_share_link_next(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco_sharelink,
) -> None:
    """Tests playing a share link with enqueue option next."""
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "playlist",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _share_link,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.NEXT,
        },
        blocking=True,
    )
    assert soco_sharelink.add_share_link_to_queue.call_count == 1
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].args[0] == _share_link
    )
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].kwargs["position"] == 1
    )
    assert (
        "dc_title"
        not in soco_sharelink.add_share_link_to_queue.call_args_list[0].kwargs
    )


async def test_play_media_share_link_play(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco_sharelink,
) -> None:
    """Tests playing a share link with enqueue option play."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "playlist",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _share_link,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.PLAY,
        },
        blocking=True,
    )
    assert soco_sharelink.add_share_link_to_queue.call_count == 1
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].args[0] == _share_link
    )
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].kwargs["position"] == 1
    )
    assert soco_mock.play_from_queue.call_count == 1
    soco_mock.play_from_queue.assert_called_with(9)


async def test_play_media_share_link_replace(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    soco_sharelink,
) -> None:
    """Tests playing a share link with enqueue option replace."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "playlist",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: _share_link,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.REPLACE,
        },
        blocking=True,
    )
    assert soco_mock.clear_queue.call_count == 1
    assert soco_sharelink.add_share_link_to_queue.call_count == 1
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].args[0] == _share_link
    )
    assert (
        soco_sharelink.add_share_link_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert soco_mock.play_from_queue.call_count == 1
    soco_mock.play_from_queue.assert_called_with(0)


_mock_playlists = [
    MockMusicServiceItem(
        "playlist1",
        "S://192.168.1.68/music/iTunes/iTunes%20Music%20Library.xml#GUID_1",
        "A:PLAYLISTS",
        "object.container.playlistContainer",
    ),
    MockMusicServiceItem(
        "playlist2",
        "S://192.168.1.68/music/iTunes/iTunes%20Music%20Library.xml#GUID_2",
        "A:PLAYLISTS",
        "object.container.playlistContainer",
    ),
]


@pytest.mark.parametrize(
    ("media_content_id", "expected_item_id"),
    [
        (
            _mock_playlists[0].item_id,
            _mock_playlists[0].item_id,
        ),
        (
            f"S:{_mock_playlists[1].title}",
            _mock_playlists[1].item_id,
        ),
    ],
)
async def test_play_media_music_library_playlist(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    discover,
    media_content_id,
    expected_item_id,
) -> None:
    """Test that playlists can be found by id or title."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    soco_mock.music_library.get_playlists.return_value = _mock_playlists

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "playlist",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_content_id,
        },
        blocking=True,
    )

    assert soco_mock.clear_queue.call_count == 1
    assert soco_mock.add_to_queue.call_count == 1
    assert soco_mock.add_to_queue.call_args_list[0].args[0].item_id == expected_item_id
    assert soco_mock.play_from_queue.call_count == 1


async def test_play_media_music_library_playlist_dne(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test error handling when attempting to play a non-existent playlist ."""
    media_content_id = "S:nonexistent"
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    soco_mock.music_library.get_playlists.return_value = _mock_playlists

    with pytest.raises(
        ServiceValidationError,
        match=f"Could not find Sonos playlist: {media_content_id}",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "playlist",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_content_id,
            },
            blocking=True,
        )
    assert soco_mock.play_uri.call_count == 0


async def test_play_sonos_playlist(
    hass: HomeAssistant,
    async_autosetup_sonos,
    soco: MockSoCo,
    sonos_playlists: SearchResult,
) -> None:
    """Test that sonos playlists can be played."""

    # Test a successful call
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "playlist",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "sample playlist",
        },
        blocking=True,
    )
    assert soco.clear_queue.call_count == 1
    assert soco.add_to_queue.call_count == 1
    soco.add_to_queue.asset_called_with(
        sonos_playlists[0], timeout=LONG_SERVICE_TIMEOUT
    )

    # Test playing a non-existent playlist
    soco.clear_queue.reset_mock()
    soco.add_to_queue.reset_mock()
    media_content_id: str = "bad playlist"
    with pytest.raises(
        ServiceValidationError,
        match=f"Could not find Sonos playlist: {media_content_id}",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "playlist",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_content_id,
            },
            blocking=True,
        )
    assert soco.clear_queue.call_count == 0
    assert soco.add_to_queue.call_count == 0


@pytest.mark.parametrize(
    ("source", "result"),
    [
        (
            SOURCE_LINEIN,
            {
                "switch_to_line_in": 1,
            },
        ),
        (
            SOURCE_TV,
            {
                "switch_to_tv": 1,
            },
        ),
    ],
)
@pytest.mark.parametrize("speaker_model", ["Sonos Amp"], indirect=True)
async def test_select_source_line_in_tv(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    source: str,
    result: dict[str, Any],
) -> None:
    """Test the select_source method with a variety of inputs."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.SOURCE: source,
        },
        blocking=True,
    )
    assert soco_mock.switch_to_line_in.call_count == result.get("switch_to_line_in", 0)
    assert soco_mock.switch_to_tv.call_count == result.get("switch_to_tv", 0)


@pytest.mark.parametrize(
    ("source", "result"),
    [
        (
            "James Taylor Radio",
            {
                "play_uri": 1,
                "play_uri_uri": "x-sonosapi-radio:ST%3aetc",
                "play_uri_title": "James Taylor Radio",
                "play_uri_meta": (
                    '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/"'
                    ' xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"'
                    ' xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/"'
                    ' xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">'
                    '<item id="100c2068ST%3a1683194971234567890"'
                    ' parentID="10fe2064myStations" restricted="true">'
                    "<dc:title>James Taylor Radio</dc:title>"
                    "<upnp:class>object.item.audioItem.audioBroadcast"
                    ".#station</upnp:class>"
                    '<desc id="cdudn"'
                    ' nameSpace="urn:schemas-rinconnetworks-com:metadata-1-0/">'
                    "SA_RINCON60423_X_#Svc60423-99999999-Token"
                    "</desc></item></DIDL-Lite>"
                ),
            },
        ),
        (
            "66 - Watercolors",
            {
                "play_uri": 1,
                "play_uri_uri": (
                    "x-sonosapi-hls:Api%3atune%3aliveAudio%3ajazzcafe%3aetc"
                ),
                "play_uri_title": "66 - Watercolors",
                "play_uri_meta": (
                    '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/"'
                    ' xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"'
                    ' xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/"'
                    ' xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">'
                    '<item id="10090120Api%3atune%3aliveAudio%3ajazzcafe'
                    '%3ae4b5402c-9999-9999-9999-4bc8e2cdccce"'
                    ' parentID="10086064live%3f93b0b9cb-9999-9999-9999'
                    '-bcf75971fcfe" restricted="false">'
                    "<dc:title>66 - Watercolors</dc:title>"
                    "<upnp:class>object.item.audioItem.audioBroadcast"
                    "</upnp:class>"
                    '<desc id="cdudn"'
                    ' nameSpace="urn:schemas-rinconnetworks-com:metadata-1-0/">'
                    "SA_RINCON9479_X_#Svc9479-99999999-Token"
                    "</desc></item></DIDL-Lite>"
                ),
            },
        ),
        (
            "American Tall Tales",
            {
                "play_uri": 1,
                "play_uri_uri": (
                    "x-rincon-cpcontainer:101340c8reftitle"
                    "%C9F27_com?sid=239&flags=16584&sn=5"
                ),
                "play_uri_title": "American Tall Tales",
                "play_uri_meta": (
                    '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/"'
                    ' xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"'
                    ' xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/"'
                    ' xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">'
                    '<item id="101340c8reftitleC9F27_com"'
                    ' parentID="101340c8reftitleC9F27_com" restricted="true">'
                    "<dc:title>American Tall Tales</dc:title>"
                    "<upnp:class>object.item.audioItem.audioBook</upnp:class>"
                    '<desc id="cdudn"'
                    ' nameSpace="urn:schemas-rinconnetworks-com:metadata-1-0/">'
                    "SA_RINCON61191_X_#Svc6-0-Token"
                    "</desc></item></DIDL-Lite>"
                ),
            },
        ),
    ],
)
@pytest.mark.parametrize("speaker_model", ["Sonos Amp"], indirect=True)
async def test_select_source_play_uri(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    source: str,
    result: dict[str, Any],
) -> None:
    """Test the select_source method with a variety of inputs."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.SOURCE: source,
        },
        blocking=True,
    )
    assert soco_mock.play_uri.call_count == result.get("play_uri")
    soco_mock.play_uri.assert_called_with(
        result.get("play_uri_uri"),
        title=result.get("play_uri_title"),
        meta=result.get("play_uri_meta"),
        timeout=LONG_SERVICE_TIMEOUT,
    )


@pytest.mark.parametrize(
    ("source", "result"),
    [
        (
            "1984",
            {
                "add_to_queue": 1,
                "add_to_queue_item_id": "A:ALBUMARTIST/Aerosmith/1984",
                "clear_queue": 1,
                "play_from_queue": 1,
            },
        ),
    ],
)
@pytest.mark.parametrize("speaker_model", ["Sonos Amp"], indirect=True)
async def test_select_source_play_queue(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
    source: str,
    result: dict[str, Any],
) -> None:
    """Test the select_source method with a variety of inputs."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.SOURCE: source,
        },
        blocking=True,
    )
    assert soco_mock.clear_queue.call_count == result.get("clear_queue")
    assert soco_mock.add_to_queue.call_count == result.get("add_to_queue")
    assert soco_mock.add_to_queue.call_args_list[0].args[0].item_id == result.get(
        "add_to_queue_item_id"
    )
    assert (
        soco_mock.add_to_queue.call_args_list[0].kwargs["timeout"]
        == LONG_SERVICE_TIMEOUT
    )
    assert soco_mock.play_from_queue.call_count == result.get("play_from_queue")
    soco_mock.play_from_queue.assert_called_with(0)


@pytest.mark.parametrize("speaker_model", ["Sonos Amp"], indirect=True)
async def test_select_source_error(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
) -> None:
    """Test the select_source method with a variety of inputs."""
    with pytest.raises(ServiceValidationError) as sve:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.SOURCE: "invalid_source",
            },
            blocking=True,
        )
    assert "invalid_source" in str(sve.value)
    assert "Could not find a Sonos favorite" in str(sve.value)


async def test_shuffle_set(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
) -> None:
    """Test the set shuffle method."""
    assert soco.play_mode == "NORMAL"

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SHUFFLE_SET,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.SHUFFLE: True,
        },
        blocking=True,
    )
    assert soco.play_mode == "SHUFFLE_NOREPEAT"

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SHUFFLE_SET,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.SHUFFLE: False,
        },
        blocking=True,
    )
    assert soco.play_mode == "NORMAL"


async def test_shuffle_get(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    no_media_event: SonosMockEvent,
) -> None:
    """Test the get shuffle attribute by simulating a Sonos Event."""
    subscription = soco.avTransport.subscribe.return_value
    sub_callback = subscription.callback

    state = hass.states.get("media_player.zone_a")
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE] is False

    no_media_event.variables["current_play_mode"] = "SHUFFLE_NOREPEAT"
    sub_callback(no_media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("media_player.zone_a")
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE] is True

    # The integration keeps a copy of the last event to check for
    # changes, so we create a new event.
    no_media_event = SonosMockEvent(
        soco, soco.avTransport, no_media_event.variables.copy()
    )
    no_media_event.variables["current_play_mode"] = "NORMAL"
    sub_callback(no_media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("media_player.zone_a")
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE] is False


async def test_repeat_set(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
) -> None:
    """Test the set repeat method."""
    assert soco.play_mode == "NORMAL"
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL,
        },
        blocking=True,
    )
    assert soco.play_mode == "REPEAT_ALL"

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.REPEAT: RepeatMode.ONE,
        },
        blocking=True,
    )
    assert soco.play_mode == "REPEAT_ONE"

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.REPEAT_SET,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.REPEAT: RepeatMode.OFF,
        },
        blocking=True,
    )
    assert soco.play_mode == "NORMAL"


async def test_repeat_get(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    no_media_event: SonosMockEvent,
) -> None:
    """Test the get repeat attribute by simulating a Sonos Event."""
    subscription = soco.avTransport.subscribe.return_value
    sub_callback = subscription.callback

    state = hass.states.get("media_player.zone_a")
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_REPEAT] == RepeatMode.OFF
    )

    no_media_event.variables["current_play_mode"] = "REPEAT_ALL"
    sub_callback(no_media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("media_player.zone_a")
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_REPEAT] == RepeatMode.ALL
    )

    no_media_event = SonosMockEvent(
        soco, soco.avTransport, no_media_event.variables.copy()
    )
    no_media_event.variables["current_play_mode"] = "REPEAT_ONE"
    sub_callback(no_media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("media_player.zone_a")
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_REPEAT] == RepeatMode.ONE
    )

    no_media_event = SonosMockEvent(
        soco, soco.avTransport, no_media_event.variables.copy()
    )
    no_media_event.variables["current_play_mode"] = "NORMAL"
    sub_callback(no_media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("media_player.zone_a")
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_REPEAT] == RepeatMode.OFF
    )


async def test_play_media_favorite_item_id(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    async_autosetup_sonos,
) -> None:
    """Test playing media with a favorite item id."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "favorite_item_id",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "FV:2/4",
        },
        blocking=True,
    )
    assert soco_mock.play_uri.call_count == 1
    assert (
        soco_mock.play_uri.call_args_list[0].args[0]
        == "x-sonosapi-hls:Api%3atune%3aliveAudio%3ajazzcafe%3aetc"
    )
    assert (
        soco_mock.play_uri.call_args_list[0].kwargs["timeout"] == LONG_SERVICE_TIMEOUT
    )
    assert soco_mock.play_uri.call_args_list[0].kwargs["title"] == "66 - Watercolors"

    # Test exception handling with an invalid id.
    with pytest.raises(ValueError) as sve:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "favorite_item_id",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "UNKNOWN_ID",
            },
            blocking=True,
        )
    assert "UNKNOWN_ID" in str(sve.value)


async def _setup_hass(hass: HomeAssistant):
    await async_setup_component(
        hass,
        DOMAIN,
        {
            "sonos": {
                "media_player": {
                    "interface_addr": "127.0.0.1",
                    "hosts": ["10.10.10.1", "10.10.10.2"],
                }
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("snapshot_group", "restore_group"),
    [
        pytest.param(True, True, id="group"),
        pytest.param(False, False, id="single"),
        pytest.param(True, False, id="restore-single-from-group"),
    ],
)
async def test_service_snapshot_restore(
    hass: HomeAssistant,
    snapshot_group: bool,
    restore_group: bool,
    sonos_setup_two_speakers: list[MockSoCo],
) -> None:
    """Check which speakers are included in each snapshot and restore."""
    coordinator, member = sonos_setup_two_speakers
    group_speakers(coordinator, member)
    await hass.async_block_till_done(wait_background_tasks=True)
    data = {
        TargetKey.ENTITY_ID: "media_player.living_room",
        SonosServiceArgument.WITH_GROUP: snapshot_group,
    }
    expected = {coordinator, member} if snapshot_group else {coordinator}
    with patch(
        "homeassistant.components.sonos.speaker.Snapshot.snapshot", autospec=True
    ) as snapshot:
        await hass.services.async_call(
            DOMAIN, SonosService.SNAPSHOT, data, blocking=True
        )
    assert snapshot.call_count == len(expected)
    assert {c.args[0].device for c in snapshot.call_args_list} == expected
    data[SonosServiceArgument.WITH_GROUP] = restore_group
    expected = {coordinator, member} if restore_group else {coordinator}
    with patch(
        "homeassistant.components.sonos.speaker.Snapshot.restore", autospec=True
    ) as restore:
        await hass.services.async_call(
            DOMAIN, SonosService.RESTORE, data, blocking=True
        )
    assert restore.call_count == len(expected)
    assert {c.args[0].device for c in restore.call_args_list} == expected


async def test_volume(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
) -> None:
    """Test the media player volume services."""
    initial_volume = soco.volume

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
        },
        blocking=True,
    )
    assert soco.volume == initial_volume + VOLUME_INCREMENT

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
        },
        blocking=True,
    )
    assert soco.volume == initial_volume

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.VOLUME_LEVEL: 0.57,
        },
        blocking=True,
    )
    # SoCo uses 0..100 for its range.
    assert soco.volume == 57


@pytest.mark.parametrize(
    ("service", "client_call"),
    [
        (MediaPlayerService.MEDIA_PLAY, "play"),
        (MediaPlayerService.MEDIA_PAUSE, "pause"),
        (MediaPlayerService.MEDIA_STOP, "stop"),
        (MediaPlayerService.MEDIA_NEXT_TRACK, "next"),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, "previous"),
        (MediaPlayerService.CLEAR_PLAYLIST, "clear_queue"),
    ],
)
async def test_media_transport(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    service: str,
    client_call: str,
) -> None:
    """Test the media player transport services."""
    await hass.services.async_call(
        MP_DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
        },
        blocking=True,
    )
    assert getattr(soco, client_call).call_count == 1


@pytest.mark.parametrize(
    ("transport_state", "title", "expected_state"),
    [
        ("PAUSED_PLAYBACK", "Something", "paused"),
        ("PAUSED_PLAYBACK", None, "idle"),
        ("PAUSED_PLAYBACK", " ", "idle"),
        ("STOPPED", "Something", "paused"),
        ("STOPPED", None, "idle"),
        ("STOPPED", " ", "idle"),
    ],
)
async def test_state_paused_idle(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    no_media_event: SonosMockEvent,
    transport_state: str,
    title: str | None,
    expected_state: str,
) -> None:
    """Test that idle is returned when title is None or whitespace, paused otherwise."""
    soco.get_current_track_info.return_value = {
        "title": title,
        "artist": "",
        "album": "",
        "album_art": "",
        "position": "NOT_IMPLEMENTED",
        "playlist_position": "1",
        "duration": "NOT_IMPLEMENTED",
        "uri": "x-file-cifs://192.168.42.10/music/track.mp3",
        "metadata": "NOT_IMPLEMENTED",
    }
    no_media_event.variables["transport_state"] = transport_state
    soco.avTransport.subscribe.return_value.callback(no_media_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("media_player.zone_a")
    assert state.state == expected_state


HASS_MEDIA_URI = "http://10.0.0.1:8123/media/local/chime.mp3?authSig=abc"
QUEUE_URI = "x-rincon-queue:RINCON_test#0"
RELEASE_CALL = call(
    [
        ("InstanceID", 0),
        ("CurrentURI", QUEUE_URI),
        ("CurrentURIMetaData", ""),
    ]
)
HASS_TRACK = {"current_track_uri": HASS_MEDIA_URI}


@pytest.fixture
def internal_url(hass: HomeAssistant) -> None:
    """Make HASS_MEDIA_URI point at this Home Assistant instance."""
    hass.config.internal_url = "http://10.0.0.1:8123"


async def _send_events(
    hass: HomeAssistant,
    soco: MockSoCo,
    base_variables: dict[str, Any],
    events: list[dict[str, Any]],
) -> None:
    """Send AVTransport events one at a time and wait for their updates."""
    for event_vars in events:
        event = SonosMockEvent(soco, soco.avTransport, base_variables | event_vars)
        soco.avTransport.subscribe.return_value.callback(event)
        await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("transport_uri", "track_uri", "states", "expected_calls"),
    [
        pytest.param(
            HASS_MEDIA_URI,
            HASS_MEDIA_URI,
            ["STOPPED", "PLAYING", "STOPPED"],
            [RELEASE_CALL],
            id="finished",
        ),
        pytest.param(
            HASS_MEDIA_URI, HASS_MEDIA_URI, ["STOPPED"], [], id="not_yet_played"
        ),
        pytest.param(
            HASS_MEDIA_URI,
            HASS_MEDIA_URI,
            ["PLAYING", "PAUSED_PLAYBACK"],
            [],
            id="paused",
        ),
        pytest.param(
            QUEUE_URI,
            HASS_MEDIA_URI,
            ["PLAYING", "STOPPED"],
            [],
            id="queue",
        ),
        pytest.param(
            "http://10.0.0.1:8123/local/chime.mp3",
            "",
            ["PLAYING", "STOPPED"],
            [],
            id="unsigned",
        ),
        pytest.param(
            "http://10.0.0.2/chime.mp3?authSig=abc",
            "",
            ["PLAYING", "STOPPED"],
            [],
            id="other_host",
        ),
    ],
)
@pytest.mark.usefixtures("async_autosetup_sonos", "internal_url")
async def test_release_finished_hass_media(
    hass: HomeAssistant,
    soco: MockSoCo,
    no_media_event: SonosMockEvent,
    transport_uri: str,
    track_uri: str,
    states: list[str],
    expected_calls: list[_Call],
) -> None:
    """Test finished signed Home Assistant media is replaced by the queue."""
    # Speakers only include the transport URI in events when it changes
    events = [{"transport_state": states[0], "av_transport_uri": transport_uri}] + [
        {"transport_state": state} for state in states[1:]
    ]
    await _send_events(
        hass,
        soco,
        no_media_event.variables | {"current_track_uri": track_uri},
        events,
    )

    assert soco.avTransport.SetAVTransportURI.call_args_list == expected_calls


@pytest.mark.parametrize(
    "events",
    [
        pytest.param(
            [
                HASS_TRACK
                | {"transport_state": "STOPPED", "av_transport_uri": HASS_MEDIA_URI},
                HASS_TRACK | {"transport_state": "PLAYING"},
                # Switching source while playing only reports the new URI in a
                # transition
                {"transport_state": "TRANSITIONING", "av_transport_uri": QUEUE_URI},
                {"transport_state": "PLAYING"},
                {"transport_state": "STOPPED"},
            ],
            id="switched_during_transition",
        ),
        pytest.param(
            [
                HASS_TRACK
                | {"transport_state": "STOPPED", "av_transport_uri": HASS_MEDIA_URI},
                HASS_TRACK | {"transport_state": "PLAYING"},
                HASS_TRACK | {"transport_state": "PAUSED_PLAYBACK"},
                # Loading the same URL again reports it
                HASS_TRACK
                | {"transport_state": "STOPPED", "av_transport_uri": HASS_MEDIA_URI},
                # Later loading updates only include what changed
                HASS_TRACK | {"transport_state": "STOPPED", "number_of_tracks": "2"},
                HASS_TRACK | {"transport_state": "PLAYING"},
            ],
            id="paused_media_replayed",
        ),
        pytest.param(
            [
                HASS_TRACK
                | {"transport_state": "STOPPED", "av_transport_uri": HASS_MEDIA_URI},
                HASS_TRACK | {"transport_state": "PLAYING"},
                HASS_TRACK | {"transport_state": "PAUSED_PLAYBACK"},
                HASS_TRACK
                | {
                    "transport_state": "TRANSITIONING",
                    "av_transport_uri": HASS_MEDIA_URI,
                },
                HASS_TRACK | {"transport_state": "STOPPED", "number_of_tracks": "2"},
                HASS_TRACK | {"transport_state": "PLAYING"},
            ],
            id="paused_media_replayed_with_transition",
        ),
        pytest.param(
            [
                HASS_TRACK
                | {"transport_state": "PLAYING", "av_transport_uri": HASS_MEDIA_URI},
                {
                    "transport_state": "PLAYING",
                    "av_transport_uri": "x-rincon:RINCON_other",
                    "current_track_uri": "x-rincon:RINCON_other",
                },
                {"transport_state": "STOPPED"},
            ],
            id="joined_group",
        ),
    ],
)
@pytest.mark.usefixtures("async_autosetup_sonos", "internal_url")
async def test_release_skipped(
    hass: HomeAssistant,
    soco: MockSoCo,
    no_media_event: SonosMockEvent,
    events: list[dict[str, Any]],
) -> None:
    """Test signed Home Assistant media is not released while still in use."""
    await _send_events(hass, soco, no_media_event.variables, events)

    soco.avTransport.SetAVTransportURI.assert_not_called()


@pytest.mark.parametrize(
    ("transport_uri", "expected_calls"),
    [
        pytest.param(HASS_MEDIA_URI, [RELEASE_CALL], id="stale_transport"),
        pytest.param(QUEUE_URI, [], id="queue"),
    ],
)
@pytest.mark.usefixtures("internal_url")
async def test_release_stale_hass_media_on_startup(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    current_track_info: dict[str, Any],
    transport_uri: str,
    expected_calls: list[_Call],
) -> None:
    """Test signed Home Assistant media left from before a restart is released."""
    soco.get_current_transport_info.return_value = {
        "current_transport_state": "STOPPED"
    }
    soco.get_current_track_info.return_value = current_track_info | {
        "uri": HASS_MEDIA_URI
    }
    soco.avTransport.GetMediaInfo.return_value = {"CurrentURI": transport_uri}

    await async_setup_sonos()

    assert soco.avTransport.SetAVTransportURI.call_args_list == expected_calls


@pytest.mark.usefixtures("internal_url")
async def test_release_skipped_when_loading_after_startup_transition(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    no_media_event: SonosMockEvent,
) -> None:
    """Test media loaded right after startup is not released before it plays."""
    soco.get_current_transport_info.return_value = {
        "current_transport_state": "TRANSITIONING"
    }
    await async_setup_sonos()

    events = [
        {"transport_state": "STOPPED", "av_transport_uri": HASS_MEDIA_URI},
        {"transport_state": "PLAYING"},
    ]
    await _send_events(hass, soco, no_media_event.variables | HASS_TRACK, events)

    soco.avTransport.SetAVTransportURI.assert_not_called()


async def _fallback_poll(
    hass: HomeAssistant,
    soco: MockSoCo,
    freezer: FrozenDateTimeFactory,
    state: str,
) -> None:
    """Report the transport state and let the fallback poll run."""
    soco.get_current_transport_info.return_value = {"current_transport_state": state}
    poll_count = soco.get_current_transport_info.call_count
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert soco.get_current_transport_info.call_count == poll_count + 1


@pytest.mark.usefixtures("async_autosetup_sonos", "internal_url")
async def test_release_skipped_when_polled_media_replayed(
    hass: HomeAssistant,
    soco: MockSoCo,
    current_track_info: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polling clears played media once another source is seen."""
    soco.avTransport.GetMediaInfo.return_value = {"CurrentURI": HASS_MEDIA_URI}
    polls = [
        ("PLAYING", HASS_MEDIA_URI),
        ("PLAYING", "x-sonosapi-stream:s1234?sid=254"),
        # Sonos reports STOPPED before playing the same media again
        ("STOPPED", HASS_MEDIA_URI),
    ]
    for state, uri in polls:
        soco.get_current_track_info.return_value = current_track_info | {"uri": uri}
        await _fallback_poll(hass, soco, freezer, state)

    soco.avTransport.SetAVTransportURI.assert_not_called()


@pytest.mark.usefixtures("async_autosetup_sonos", "internal_url")
async def test_release_skipped_when_polled_paused_media_replayed(
    hass: HomeAssistant,
    soco: MockSoCo,
    current_track_info: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polling does not release paused media that is played again."""
    soco.avTransport.GetMediaInfo.return_value = {"CurrentURI": HASS_MEDIA_URI}
    soco.get_current_track_info.return_value = current_track_info | {
        "uri": HASS_MEDIA_URI
    }

    await _fallback_poll(hass, soco, freezer, "PLAYING")
    await _fallback_poll(hass, soco, freezer, "PAUSED_PLAYBACK")
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: HASS_MEDIA_URI,
        },
        blocking=True,
    )
    # Sonos reports STOPPED while loading the same media again
    await _fallback_poll(hass, soco, freezer, "STOPPED")

    soco.avTransport.SetAVTransportURI.assert_not_called()


@pytest.mark.usefixtures("async_autosetup_sonos", "internal_url")
async def test_release_hass_media_retried_after_failure(
    hass: HomeAssistant,
    soco: MockSoCo,
    no_media_event: SonosMockEvent,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed release is retried on the next stopped update."""
    soco.avTransport.SetAVTransportURI.side_effect = [
        SoCoUPnPException("UPnP Error 701 received", "701", ""),
        None,
    ]
    events = [
        {"transport_state": "PLAYING", "av_transport_uri": HASS_MEDIA_URI},
        {"transport_state": "STOPPED"},
        # Identical events are dropped as duplicates
        {"transport_state": "STOPPED", "number_of_tracks": "1"},
    ]
    await _send_events(hass, soco, no_media_event.variables | HASS_TRACK, events)

    assert soco.avTransport.SetAVTransportURI.call_args_list == [
        RELEASE_CALL,
        RELEASE_CALL,
    ]
    assert "Failed to release finished media" in caplog.text
    assert hass.states.get("media_player.zone_a").state == MediaPlayerState.IDLE


async def test_play_media_announce(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    sonos_websocket,
) -> None:
    """Test playing media with the announce."""
    content_id: str = "http://10.0.0.1:8123/local/sounds/doorbell.mp3"
    volume: float = 0.30

    # Test the success path
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: content_id,
            MediaPlayerServiceArgument.ANNOUNCE: True,
            MediaPlayerServiceArgument.EXTRA: {"volume": volume},
        },
        blocking=True,
    )
    assert sonos_websocket.play_clip.call_count == 1
    sonos_websocket.play_clip.assert_called_with(content_id, volume=volume)

    # Test receiving a websocket exception
    sonos_websocket.play_clip.reset_mock()
    sonos_websocket.play_clip.side_effect = SonosWebsocketError("Error Message")
    with pytest.raises(
        HomeAssistantError,
        match="An error occurred while communicating with the Sonos speaker",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: content_id,
                MediaPlayerServiceArgument.ANNOUNCE: True,
            },
            blocking=True,
        )
    assert sonos_websocket.play_clip.call_count == 1
    sonos_websocket.play_clip.assert_called_with(content_id, volume=None)

    # Test receiving a non success result
    sonos_websocket.play_clip.reset_mock()
    sonos_websocket.play_clip.side_effect = None
    retval = {"success": 0}
    sonos_websocket.play_clip.return_value = [retval, {}]
    with pytest.raises(
        HomeAssistantError, match=f"Announcing clip {content_id} failed {retval}"
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: content_id,
                MediaPlayerServiceArgument.ANNOUNCE: True,
            },
            blocking=True,
        )
    assert sonos_websocket.play_clip.call_count == 1

    # Test speakers that do not support announce. This
    # will result in playing the clip directly via play_uri
    sonos_websocket.play_clip.reset_mock()
    sonos_websocket.play_clip.side_effect = None
    retval = {"success": 0, "type": "globalError"}
    sonos_websocket.play_clip.return_value = [retval, {}]

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: content_id,
            MediaPlayerServiceArgument.ANNOUNCE: True,
        },
        blocking=True,
    )
    assert sonos_websocket.play_clip.call_count == 1
    soco.play_uri.assert_called_with(content_id, force_radio=False)


@pytest.mark.parametrize(
    ("content_id", "expect_warning"),
    [
        pytest.param(
            "http://10.0.0.1:8123/api/tts_proxy/abc123.mp3",
            False,
            id="mp3_no_warning",
        ),
        pytest.param(
            "http://10.0.0.1:8123/api/tts_proxy/abc123.wav",
            False,
            id="wav_no_warning",
        ),
        pytest.param(
            "http://10.0.0.1:8123/api/tts_proxy/abc123.flac",
            True,
            id="flac_warns_and_plays",
        ),
        pytest.param(
            "http://10.0.0.1:8123/api/tts_proxy/abc123",
            False,
            id="no_extension_no_warning",
        ),
    ],
)
async def test_play_media_announce_format_warning(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    sonos_websocket,
    content_id: str,
    expect_warning: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that announce logs a warning for unsupported file formats."""
    caplog.clear()
    caplog.set_level(
        logging.WARNING, logger="homeassistant.components.sonos.media_player"
    )
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "music",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: content_id,
            MediaPlayerServiceArgument.ANNOUNCE: True,
        },
        blocking=True,
    )
    assert sonos_websocket.play_clip.call_count == 1
    warning_logged = "only supports MP3 and WAV" in caplog.text
    assert warning_logged == expect_warning


async def test_media_get_queue(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    soco_factory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test getting the media queue."""
    soco_mock = soco_factory.mock_list.get("192.168.42.2")
    result = await hass.services.async_call(
        DOMAIN,
        SonosService.GET_QUEUE,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
        },
        blocking=True,
        return_response=True,
    )
    soco_mock.get_queue.assert_called_with(max_items=0)
    assert result == snapshot


FAVORITE_TITLES = [
    "66 - Watercolors",
    "Les P'tits Bateaux",
    "James Taylor Radio",
    "1984",
    "American Tall Tales",
    "sample playlist",
]


@pytest.mark.parametrize(
    ("speaker_model", "source_list"),
    [
        ("Sonos Arc Ultra", [SOURCE_TV, *FAVORITE_TITLES]),
        ("Sonos Arc", [SOURCE_TV, *FAVORITE_TITLES]),
        ("Sonos Playbar", [SOURCE_TV, *FAVORITE_TITLES]),
        ("Sonos Connect", [SOURCE_LINEIN, *FAVORITE_TITLES]),
        ("Sonos Play:5", [SOURCE_LINEIN, *FAVORITE_TITLES]),
        ("Sonos Amp", [SOURCE_LINEIN, SOURCE_TV, *FAVORITE_TITLES]),
        ("Sonos Era", FAVORITE_TITLES),
    ],
    indirect=["speaker_model"],
)
async def test_media_source_list(
    hass: HomeAssistant,
    async_autosetup_sonos,
    speaker_model: str,
    source_list: list[str],
) -> None:
    """Test the mapping between the speaker model name and source_list."""
    state = hass.states.get("media_player.zone_a")
    assert (
        state.attributes.get(MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST)
        == source_list
    )
    features = MediaPlayerEntityFeature(state.attributes["supported_features"])
    assert features & MediaPlayerEntityFeature.SELECT_SOURCE


@pytest.mark.parametrize(
    ("speaker_model", "expected_sources", "expected_after_clear"),
    [
        ("Model Name", FAVORITE_TITLES, None),
        ("Sonos Arc Ultra", [SOURCE_TV, *FAVORITE_TITLES], [SOURCE_TV]),
        (
            "Sonos Amp",
            [SOURCE_LINEIN, SOURCE_TV, *FAVORITE_TITLES],
            [SOURCE_LINEIN, SOURCE_TV],
        ),
    ],
    indirect=["speaker_model"],
)
async def test_source_list_favorites_cleared(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    speaker_model: str,
    expected_sources: list[str],
    expected_after_clear: list[str] | None,
) -> None:
    """Test source_list and SELECT_SOURCE update when favorites are cleared."""
    entity_id = "media_player.zone_a"

    state = hass.states.get(entity_id)
    assert (
        state.attributes.get(MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST)
        == expected_sources
    )
    features = MediaPlayerEntityFeature(state.attributes["supported_features"])
    assert features & MediaPlayerEntityFeature.SELECT_SOURCE

    # Clear favorites via the music library mock
    empty_favorites = SearchResult([], "favorites", 0, 0, 2)
    soco.music_library.get_sonos_favorites.return_value = empty_favorites
    soco.music_library.get_music_library_information.side_effect = None
    soco.music_library.get_music_library_information.return_value = SearchResult(
        [], "sonos_playlists", 0, 0, 0
    )

    # Trigger a favorites cache update via the content directory event
    service = soco.contentDirectory
    subscription = service.subscribe.return_value
    favorites_event = SonosMockEvent(
        soco,
        service,
        {"favorites_update_id": "2", "container_update_i_ds": "FV:2,2"},
    )
    subscription.callback(event=favorites_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert (
        state.attributes.get(MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST)
        == expected_after_clear
    )
    features = MediaPlayerEntityFeature(state.attributes["supported_features"])
    assert bool(features & MediaPlayerEntityFeature.SELECT_SOURCE) == (
        expected_after_clear is not None
    )


async def test_service_update_alarm(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
) -> None:
    """Test updating an alarm."""

    await hass.services.async_call(
        DOMAIN,
        SonosService.UPDATE_ALARM,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            SonosServiceArgument.ALARM_ID: 14,
            SonosServiceArgument.TIME: "07:15:00",
            SonosServiceArgument.VOLUME: 0.25,
            SonosServiceArgument.INCLUDE_LINKED_ZONES: True,
            SonosServiceArgument.ENABLED: True,
        },
        blocking=True,
    )

    assert soco.alarmClock.UpdateAlarm.call_count == 1
    assert soco.alarmClock.UpdateAlarm.call_args.args[0] == [
        ("ID", "14"),
        ("StartLocalTime", "07:15:00"),
        ("Duration", "02:00:00"),
        ("Recurrence", "DAILY"),
        ("Enabled", "1"),
        ("RoomUUID", "RINCON_test"),
        ("ProgramURI", "x-rincon-buzzer:0"),
        ("ProgramMetaData", ""),
        ("PlayMode", "SHUFFLE_NOREPEAT"),
        ("Volume", 25),
        ("IncludeLinkedZones", "1"),
    ]
    # Toggling the alarm switch keeps the updated alarm settings.
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.zone_a_daily_alarm_07_00"},
        blocking=True,
    )
    assert soco.alarmClock.UpdateAlarm.call_count == 2
    sent = dict(soco.alarmClock.UpdateAlarm.call_args.args[0])
    assert sent["StartLocalTime"] == "07:15:00"
    assert sent["IncludeLinkedZones"] == "1"
    assert sent["Enabled"] == "0"


async def test_service_update_alarm_dne(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
) -> None:
    """Test updating an alarm that does not exist."""

    with pytest.raises(
        ServiceValidationError,
        match="Alarm 99 does not exist and cannot be updated",
    ):
        await hass.services.async_call(
            DOMAIN,
            SonosService.UPDATE_ALARM,
            {
                TargetKey.ENTITY_ID: "media_player.zone_a",
                SonosServiceArgument.ALARM_ID: 99,
                SonosServiceArgument.TIME: "07:15:00",
                SonosServiceArgument.VOLUME: 0.25,
                SonosServiceArgument.INCLUDE_LINKED_ZONES: True,
                SonosServiceArgument.ENABLED: True,
            },
            blocking=True,
        )
    assert soco.alarmClock.UpdateAlarm.call_count == 0


@pytest.mark.freeze_time("2024-01-01T12:00:00Z")
async def test_position_updates(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    media_event: SonosMockEvent,
    current_track_info: dict[str, Any],
) -> None:
    """Test the media player position updates."""

    soco.get_current_track_info.return_value = current_track_info
    soco.avTransport.subscribe.return_value.callback(media_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity_id = "media_player.zone_a"
    state = hass.states.get(entity_id)

    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 42
    # updated_at should be recent
    updated_at = state.attributes[
        MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT
    ]
    assert updated_at == dt_util.utcnow()

    # Position only updated by 1 second; should not update attributes
    new_track_info = current_track_info.copy()
    new_track_info["position"] = "00:00:43"
    soco.get_current_track_info.return_value = new_track_info
    new_media_event = SonosMockEvent(
        soco, soco.avTransport, media_event.variables.copy()
    )
    new_media_event.variables["position"] = "00:00:43"
    with freeze_time("2024-01-01T12:00:01Z"):
        soco.avTransport.subscribe.return_value.callback(new_media_event)
        await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 42
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        == updated_at
    )

    # Position jumped by more than 1.5 seconds; should update position
    new_track_info = current_track_info.copy()
    new_track_info["position"] = "00:01:10"
    soco.get_current_track_info.return_value = new_track_info
    new_media_event = SonosMockEvent(
        soco, soco.avTransport, media_event.variables.copy()
    )
    new_media_event.variables["position"] = "00:01:10"
    with freeze_time("2024-01-01T12:00:11Z"):
        soco.avTransport.subscribe.return_value.callback(new_media_event)
        await hass.async_block_till_done(wait_background_tasks=True)
        state = hass.states.get(entity_id)
        assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 70
        assert (
            state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
            == dt_util.utcnow()
        )


async def test_position_repolled_after_transport_change(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    media_event: SonosMockEvent,
    current_track_info: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the position is re-polled once after a transport change settles."""
    entity_id = "media_player.zone_a"

    # Speaker reports 0:00:00 while the stream rebuffers on resume
    soco.get_current_track_info.return_value = current_track_info | {
        "position": "00:00:00"
    }
    soco.avTransport.subscribe.return_value.callback(media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 0

    # A second event within the delay restarts the timer
    freezer.tick(1)
    second_event = SonosMockEvent(
        soco, soco.avTransport, media_event.variables | {"current_play_mode": "SHUFFLE"}
    )
    soco.avTransport.subscribe.return_value.callback(second_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    poll_count = soco.get_current_track_info.call_count

    soco.get_current_track_info.return_value = current_track_info | {
        "position": "00:00:45"
    }
    freezer.tick(1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert soco.get_current_track_info.call_count == poll_count

    freezer.tick(1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert soco.get_current_track_info.call_count == poll_count + 1
    state = hass.states.get(entity_id)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 45
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        == dt_util.utcnow()
    )


async def test_position_repoll_waits_for_event_update(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    media_event: SonosMockEvent,
    current_track_info: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slow event update cannot overwrite the position re-poll."""
    entity_id = "media_player.zone_a"
    started = threading.Event()
    release = threading.Event()
    stale_track_info = current_track_info | {"position": "00:00:00"}

    def slow_track_info() -> dict[str, Any]:
        started.set()
        release.wait(5)
        return stale_track_info

    soco.get_current_track_info.side_effect = slow_track_info
    poll_count = soco.get_current_track_info.call_count
    soco.avTransport.subscribe.return_value.callback(media_event)
    await hass.async_block_till_done()
    assert await hass.async_add_executor_job(started.wait, 5)

    # The event update is still waiting on the speaker, so nothing is re-polled
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert soco.get_current_track_info.call_count == poll_count + 1

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 0

    soco.get_current_track_info.side_effect = None
    soco.get_current_track_info.return_value = current_track_info | {
        "position": "00:00:45"
    }
    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 45


async def test_position_repoll_skipped_when_offline(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    media_event: SonosMockEvent,
    current_track_info: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test no position re-poll is scheduled if the speaker went offline."""
    release = threading.Event()

    def slow_track_info() -> dict[str, Any]:
        release.wait(5)
        return current_track_info

    soco.get_current_track_info.side_effect = slow_track_info
    poll_count = soco.get_current_track_info.call_count
    soco.avTransport.subscribe.return_value.callback(media_event)
    await hass.async_block_till_done()

    # The speaker goes offline while the event update is in flight
    async_dispatcher_send(hass, f"{SONOS_VANISHED}-{soco.uid}", "powered off")
    await hass.async_block_till_done()
    assert hass.states.get("media_player.zone_a").state == STATE_UNAVAILABLE

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert soco.get_current_track_info.call_count == poll_count + 1

    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert soco.get_current_track_info.call_count == poll_count + 1


async def test_position_repoll_failure(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    media_event: SonosMockEvent,
    current_track_info: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed position re-poll keeps the previous position."""
    entity_id = "media_player.zone_a"
    soco.get_current_track_info.return_value = current_track_info
    soco.avTransport.subscribe.return_value.callback(media_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    soco.get_current_track_info.side_effect = SoCoException("Unreachable")
    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 42
    assert "Error doing job" not in caplog.text


@pytest.mark.parametrize(
    ("track_info", "event_variables"),
    [
        (
            {
                "title": "Something",
                "artist": "The Beatles",
                "album": "Abbey Road",
                "album_art": "http://example.com/albumart.jpg",
                "position": "00:00:42",
                "playlist_position": "5",
                "duration": "00:02:36",
                "uri": "x-file-cifs://192.168.42.10/music/The%20Beatles/Abbey%20Road/03%20Something.mp3",
                "metadata": "NOT_IMPLEMENTED",
            },
            {},
        ),
        (
            {
                "title": "Something",
                "artist": "The Beatles",
                "album": "Abbey Road",
                "position": "00:00:42",
                "playlist_position": "5",
                "duration": "00:02:36",
                "uri": "x-file-cifs://192.168.42.10/music/The%20Beatles/Abbey%20Road/03%20Something.mp3",
                "metadata": "NOT_IMPLEMENTED",
            },
            {},
        ),
        (
            {
                "title": "Something",
                "artist": "The Beatles",
                "album": "Abbey Road",
                "album_art": "http://example.com/albumart.jpg",
                "playlist_position": "5",
                "uri": "x-file-cifs://192.168.42.10/music/The%20Beatles/Abbey%20Road/03%20Something.mp3",
                "metadata": "NOT_IMPLEMENTED",
            },
            {},
        ),
        (
            {
                "uri": "x-rincon-stream:0",
                "metadata": "NOT_IMPLEMENTED",
            },
            {
                "current_track_uri": "x-rincon-stream:0",
                "current_track_meta_data": DidlAudioLineIn("Line-in", "-1", "-1"),
            },
        ),
        (
            {
                "title": "Something",
                "artist": "The Beatles",
                "album": "Abbey Road",
                "album_art": "http://example.com/albumart.jpg",
                "playlist_position": "5",
                "uri": "x-file-cifs://192.168.42.10/music/The%20Beatles/Abbey%20Road/03%20Something.mp3",
                "metadata": "NOT_IMPLEMENTED",
            },
            {
                "enqueued_transport_uri_meta_data": DidlPlaylistContainer(
                    "My Playlist", "-1", "-1"
                )
            },
        ),
        (
            {
                "album_art": "http://example.com/albumart.jpg",
                "position": "00:00:42",
                "duration": "00:02:36",
                "uri": "x-sonosapi-stream:1234",
                "metadata": "NOT_IMPLEMENTED",
            },
            {
                "enqueued_transport_uri_meta_data": DidlAudioBroadcast(
                    "World News", "-1", "-1"
                ),
                "current_track_uri": "x-sonosapi-stream:1234",
            },
        ),
        (
            {
                "album_art": "http://example.com/albumart.jpg",
                "position": "00:00:42",
                "duration": "00:02:36",
                "uri": "x-sonosapi-stream:1234",
                "metadata": "NOT_IMPLEMENTED",
            },
            {
                "enqueued_transport_uri_meta_data": DidlAudioBroadcast(
                    "World News", "-1", "-1"
                ),
                "current_track_uri": "x-sonosapi-stream:1234",
                "current_track_meta_data": DidlAudioBroadcast(
                    "World News", "-1", "-1", radio_show="Live at 6"
                ),
            },
        ),
    ],
    ids=[
        "basic_track",
        "basic_track_no_art",
        "basic_track_no_position",
        "line_in",
        "playlist_container",
        "radio_station",
        "radio_station_with_show",
    ],
)
async def test_media_info_attributes(
    hass: HomeAssistant,
    soco: MockSoCo,
    async_autosetup_sonos,
    media_event: SonosMockEvent,
    track_info: dict[str, Any],
    event_variables: dict[str, Any],
    snapshot: SnapshotAssertion,
) -> None:
    """Test the media player info attributes using a variety of inputs."""
    media_event.variables.update(event_variables)
    soco.get_current_track_info.return_value = track_info
    soco.avTransport.subscribe.return_value.callback(media_event)

    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("media_player.zone_a")

    snapshot_keys = [
        MediaPlayerEntityStateAttribute.MEDIA_ALBUM_NAME,
        MediaPlayerEntityStateAttribute.MEDIA_ARTIST,
        MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID,
        MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE,
        MediaPlayerEntityStateAttribute.MEDIA_DURATION,
        MediaPlayerEntityStateAttribute.MEDIA_POSITION,
        MediaPlayerEntityStateAttribute.MEDIA_TITLE,
        ATTR_QUEUE_POSITION,
        EntityStateAttribute.ENTITY_PICTURE,
        MediaPlayerEntityStateAttribute.INPUT_SOURCE,
        MediaPlayerEntityStateAttribute.MEDIA_PLAYLIST,
        MediaPlayerEntityStateAttribute.MEDIA_CHANNEL,
    ]

    # Create a filtered dict of only those attributes
    filtered_attrs = {k: state.attributes.get(k) for k in snapshot_keys}

    # Use the snapshot assertion
    assert filtered_attrs == snapshot


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_sleep_timer(hass: HomeAssistant, soco: MockSoCo) -> None:
    """Set and clear the speaker sleep timer."""
    target = {TargetKey.ENTITY_ID: "media_player.zone_a"}
    await hass.services.async_call(
        DOMAIN,
        SonosService.SET_SLEEP_TIMER,
        {**target, SonosServiceArgument.SLEEP_TIME: 900},
        blocking=True,
    )
    soco.set_sleep_timer.assert_called_once_with(900)
    await hass.services.async_call(
        DOMAIN, SonosService.CLEAR_SLEEP_TIMER, target, blocking=True
    )
    soco.set_sleep_timer.assert_called_with(None)


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_queue_position_actions(hass: HomeAssistant, soco: MockSoCo) -> None:
    """Use the requested queue index for playback and removal."""
    data = {
        TargetKey.ENTITY_ID: "media_player.zone_a",
        SonosServiceArgument.QUEUE_POSITION: 2,
    }
    await hass.services.async_call(DOMAIN, SonosService.PLAY_QUEUE, data, blocking=True)
    soco.play_from_queue.assert_called_once_with(2)
    await hass.services.async_call(
        DOMAIN, SonosService.REMOVE_FROM_QUEUE, data, blocking=True
    )
    soco.remove_from_queue.assert_called_once_with(2)


@pytest.mark.usefixtures("async_autosetup_sonos")
@pytest.mark.parametrize("mute", [True, False])
async def test_mute(hass: HomeAssistant, soco: MockSoCo, mute: bool) -> None:
    """Mute or unmute the selected speaker."""
    soco.mute = not mute
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: mute,
        },
        blocking=True,
    )
    assert soco.mute is mute


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_seek(
    hass: HomeAssistant, soco: MockSoCo, media_event: SonosMockEvent
) -> None:
    """Translate a seek position in seconds to the Sonos timestamp."""
    media_event.variables["current_transport_actions"] = "Play,Seek"
    soco.avTransport.subscribe.return_value.callback(media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_SEEK,
        {
            TargetKey.ENTITY_ID: "media_player.zone_a",
            MediaPlayerServiceArgument.SEEK_POSITION: 125.5,
        },
        blocking=True,
    )
    soco.seek.assert_called_once_with("0:02:05")


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_restore_without_snapshot(hass: HomeAssistant) -> None:
    """Identify the speaker that has no snapshot."""
    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            DOMAIN,
            SonosService.RESTORE,
            {TargetKey.ENTITY_ID: "media_player.zone_a"},
            blocking=True,
        )
    assert exc.value.translation_key == "restore_missing_snapshots"
    assert exc.value.translation_placeholders == {"speakers": "Zone A"}


@pytest.mark.usefixtures("async_autosetup_sonos")
@pytest.mark.parametrize(
    "pause_error",
    [
        pytest.param(None, id="success"),
        pytest.param(
            SoCoUPnPException("Transition not available", "701", ""), id="rejected"
        ),
    ],
)
async def test_restore_playing_speaker(
    hass: HomeAssistant,
    soco: MockSoCo,
    media_event: SonosMockEvent,
    pause_error: SoCoUPnPException | None,
) -> None:
    """Restore a snapshot even when the playing speaker rejects pause."""
    data = {TargetKey.ENTITY_ID: "media_player.zone_a"}
    with patch("homeassistant.components.sonos.speaker.Snapshot.snapshot"):
        await hass.services.async_call(
            DOMAIN, SonosService.SNAPSHOT, data, blocking=True
        )
    soco.available_actions = ["Pause"]
    soco.avTransport.subscribe.return_value.callback(media_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    soco.pause.side_effect = pause_error
    with patch("homeassistant.components.sonos.speaker.Snapshot.restore") as restore:
        await hass.services.async_call(
            DOMAIN, SonosService.RESTORE, data, blocking=True
        )
    soco.pause.assert_called_once_with()
    restore.assert_called_once_with()
