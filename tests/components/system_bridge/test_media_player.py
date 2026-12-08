"""Tests for the System Bridge media player platform."""

import base64
from collections.abc import Generator
from dataclasses import replace
from http import HTTPStatus
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from systembridgeconnector.const import EventType
from systembridgeconnector.exceptions import ConnectionClosedException
from systembridgeconnector.models.audio_control import AudioControl
from systembridgeconnector.models.fixtures.modules.audio import FIXTURE_AUDIO
from systembridgeconnector.models.fixtures.modules.media import FIXTURE_MEDIA
from systembridgeconnector.models.fixtures.modules.system import FIXTURE_SYSTEM
from systembridgeconnector.models.media_control import MediaAction, MediaControl
from systembridgeconnector.models.modules import Module
from systembridgeconnector.models.modules.media import Media
from systembridgeconnector.models.modules.system import System
from systembridgeconnector.models.response import Response

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    RepeatMode,
)
from homeassistant.const import (
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import FIXTURE_REQUEST_ID

ENTITY_ID = "media_player.hostname_media"
OUTPUT_ENTITY_ID = "media_player.hostname_headphones_output"
DEFAULT_OUTPUT_ENTITY_ID = "media_player.hostname_audio"
OUTPUT_ID = "alsa_output.usb-Generic_USB_Audio-00.HiFi__Speaker__sink"
HDMI_OUTPUT_ID = "alsa_output.pci-0000_00_1f.3.hdmi-stereo"


@pytest.fixture(autouse=True)
def media_player_only() -> Generator[None]:
    """Enable only the media player platform."""
    with patch(
        "homeassistant.components.system_bridge.PLATFORMS",
        [Platform.MEDIA_PLAYER],
    ):
        yield


@pytest.fixture(autouse=True)
def player_details_backend(mock_websocket_client: MagicMock) -> Generator[None]:
    """Report a backend that lists players with their details."""
    system = replace(FIXTURE_SYSTEM, version="5.23.0")
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value, system=system
    )
    with patch("tests.components.system_bridge.FIXTURE_SYSTEM", system):
        yield


@pytest.mark.usefixtures("init_integration")
async def test_media_player_platform(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup of the media player platform."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("service", "service_data", "expected"),
    [
        pytest.param(
            MediaPlayerService.MEDIA_PLAY,
            {},
            MediaControl(action=MediaAction.PLAY.value),
            id="play",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PAUSE,
            {},
            MediaControl(action=MediaAction.PAUSE.value),
            id="pause",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_STOP,
            {},
            MediaControl(action=MediaAction.STOP.value),
            id="stop",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {},
            MediaControl(action=MediaAction.PREVIOUS.value),
            id="previous",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_NEXT_TRACK,
            {},
            MediaControl(action=MediaAction.NEXT.value),
            id="next",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_SEEK,
            {MediaPlayerServiceArgument.SEEK_POSITION: 42},
            MediaControl(action=MediaAction.SEEK.value, position=42),
            id="seek",
        ),
        pytest.param(
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.3},
            MediaControl(action=MediaAction.SET_VOLUME.value, volume=0.3),
            id="volume",
        ),
        pytest.param(
            MediaPlayerService.SHUFFLE_SET,
            {MediaPlayerServiceArgument.SHUFFLE: False},
            MediaControl(action=MediaAction.SET_SHUFFLE.value, shuffle=False),
            id="shuffle",
        ),
        pytest.param(
            MediaPlayerService.REPEAT_SET,
            {MediaPlayerServiceArgument.REPEAT: RepeatMode.OFF},
            MediaControl(action=MediaAction.SET_REPEAT.value, repeat="NONE"),
            id="repeat_off",
        ),
        pytest.param(
            MediaPlayerService.REPEAT_SET,
            {MediaPlayerServiceArgument.REPEAT: RepeatMode.ONE},
            MediaControl(action=MediaAction.SET_REPEAT.value, repeat="TRACK"),
            id="repeat_one",
        ),
        pytest.param(
            MediaPlayerService.REPEAT_SET,
            {MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL},
            MediaControl(action=MediaAction.SET_REPEAT.value, repeat="LIST"),
            id="repeat_all",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_media_control(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
    service: str,
    service_data: dict[str, Any],
    expected: MediaControl,
) -> None:
    """Test media player actions send the matching media control."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    mock_websocket_client.media_control.assert_awaited_once_with(expected)


@pytest.mark.usefixtures("init_integration")
async def test_media_without_player(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test seek, volume, shuffle and repeat are not offered without the player.

    Backends before 5.20.0 report the volume, but can't set it.
    """
    coordinator = mock_config_entry.runtime_data

    await coordinator.async_handle_module(
        Module.MEDIA,
        replace(
            FIXTURE_MEDIA,
            player=None,
            players=[],
            is_seek_enabled=None,
        ),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_ID))
    features = MediaPlayerEntityFeature(
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
    )
    assert features == (
        MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.NEXT_TRACK
    )


@pytest.mark.parametrize(
    ("entity_id", "service", "service_data", "expected"),
    [
        pytest.param(
            OUTPUT_ENTITY_ID,
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.3},
            AudioControl(id=OUTPUT_ID, volume=30),
            id="volume",
        ),
        pytest.param(
            OUTPUT_ENTITY_ID,
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
            AudioControl(id=OUTPUT_ID, muted=True),
            id="mute",
        ),
        pytest.param(
            DEFAULT_OUTPUT_ENTITY_ID,
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.3},
            AudioControl(id=OUTPUT_ID, volume=30),
            id="default_output_volume",
        ),
        pytest.param(
            DEFAULT_OUTPUT_ENTITY_ID,
            MediaPlayerService.SELECT_SOURCE,
            {MediaPlayerServiceArgument.SOURCE: "HDMI Output"},
            AudioControl(id=HDMI_OUTPUT_ID, default=True),
            id="default_output_source",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_audio_control(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
    entity_id: str,
    service: str,
    service_data: dict[str, Any],
    expected: AudioControl,
) -> None:
    """Test audio device actions send the matching audio control."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id, **service_data},
        blocking=True,
    )

    mock_websocket_client.audio_control.assert_awaited_once_with(expected)


@pytest.mark.usefixtures("init_integration")
async def test_media_player_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test picking a player shows its details and sends it the controls."""
    coordinator = mock_config_entry.runtime_data
    vlc = FIXTURE_MEDIA.players[0]
    spotify = replace(
        vlc, id="spotify", name="Spotify", status="PAUSED", title="Song", volume=0.2
    )
    await coordinator.async_handle_module(
        Module.MEDIA, replace(FIXTURE_MEDIA, players=[vlc, spotify])
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "Spotify"},
        blocking=True,
    )

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == MediaPlayerState.PAUSED
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "Spotify"
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_TITLE] == "Song"
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.2

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_PLAY,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_websocket_client.media_control.assert_awaited_once_with(
        MediaControl(action=MediaAction.PLAY.value, player="spotify")
    )

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.SOURCE: "Automatic",
        },
        blocking=True,
    )

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "Automatic"
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_TITLE]
        == FIXTURE_MEDIA.title
    )


@pytest.mark.parametrize(
    ("module", "gone"),
    [
        pytest.param(
            Module.MEDIA,
            replace(FIXTURE_MEDIA, players=FIXTURE_MEDIA.players[:1]),
            id="player_closed",
        ),
        pytest.param(
            Module.SYSTEM,
            replace(FIXTURE_SYSTEM, version="5.22.1"),
            id="no_player_details",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_media_player_source_cleared(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: Module,
    gone: Media | System,
) -> None:
    """Test the pick goes back to automatic, and stays there, once it can't be used."""
    coordinator = mock_config_entry.runtime_data
    system = coordinator.data.system
    spotify = replace(FIXTURE_MEDIA.players[0], id="spotify", name="Spotify")
    media = replace(FIXTURE_MEDIA, players=[FIXTURE_MEDIA.players[0], spotify])
    await coordinator.async_handle_module(Module.MEDIA, media)
    await hass.async_block_till_done()
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "Spotify"},
        blocking=True,
    )

    await coordinator.async_handle_module(module, gone)
    await hass.async_block_till_done()
    await coordinator.async_handle_module(Module.SYSTEM, system)
    await coordinator.async_handle_module(Module.MEDIA, media)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "Automatic"


@pytest.mark.usefixtures("init_integration")
async def test_media_player_source_named_automatic(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a player named like the automatic source can still be picked."""
    coordinator = mock_config_entry.runtime_data
    player = replace(FIXTURE_MEDIA.players[0], id="auto", name="Automatic")
    await coordinator.async_handle_module(
        Module.MEDIA, replace(FIXTURE_MEDIA, players=[player])
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.SOURCE: "Automatic (auto)",
        },
        blocking=True,
    )

    assert (state := hass.states.get(ENTITY_ID))
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE]
        == "Automatic (auto)"
    )
    assert state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST] == [
        "Automatic",
        "Automatic (auto)",
    ]


@pytest.mark.usefixtures("init_integration")
async def test_media_player_source_needs_player_details(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test players can't be picked from backends that list them without details."""
    coordinator = mock_config_entry.runtime_data

    await coordinator.async_handle_module(
        Module.SYSTEM, replace(FIXTURE_SYSTEM, version="5.22.1")
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_ID))
    features = MediaPlayerEntityFeature(
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
    )
    assert MediaPlayerEntityFeature.SELECT_SOURCE not in features
    assert MediaPlayerEntityStateAttribute.INPUT_SOURCE not in state.attributes


@pytest.mark.parametrize(
    ("entity_id", "source", "message"),
    [
        pytest.param(
            DEFAULT_OUTPUT_ENTITY_ID,
            "Speakers",
            "No audio device named Speakers",
            id="audio",
        ),
        pytest.param(
            ENTITY_ID,
            "Spotify",
            "No media player named Spotify",
            id="media",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_select_unknown_source(
    hass: HomeAssistant, entity_id: str, source: str, message: str
) -> None:
    """Test picking a source that isn't reported raises."""
    with pytest.raises(ServiceValidationError, match=message):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {TargetKey.ENTITY_ID: entity_id, MediaPlayerServiceArgument.SOURCE: source},
            blocking=True,
        )


@pytest.mark.usefixtures("init_integration")
async def test_default_output_follows_default(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test the default output player controls whichever output is the default."""
    coordinator = mock_config_entry.runtime_data
    headphones, hdmi = FIXTURE_AUDIO.outputs

    await coordinator.async_handle_module(
        Module.AUDIO,
        replace(
            FIXTURE_AUDIO,
            outputs=[replace(headphones, default=False), replace(hdmi, default=True)],
        ),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(DEFAULT_OUTPUT_ENTITY_ID))
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is True

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: DEFAULT_OUTPUT_ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: False,
        },
        blocking=True,
    )
    mock_websocket_client.audio_control.assert_awaited_once_with(
        AudioControl(id=hdmi.id, muted=False)
    )

    await coordinator.async_handle_module(
        Module.AUDIO, replace(FIXTURE_AUDIO, outputs=[hdmi])
    )
    await hass.async_block_till_done()

    # With no default, the source list still picks one
    assert (state := hass.states.get(DEFAULT_OUTPUT_ENTITY_ID))
    assert state.state == STATE_ON
    assert MediaPlayerEntityStateAttribute.INPUT_SOURCE not in state.attributes

    await coordinator.async_handle_module(
        Module.AUDIO, replace(FIXTURE_AUDIO, outputs=[])
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(DEFAULT_OUTPUT_ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_integration")
async def test_audio_device_added_and_disconnected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a new audio device is added, and is unavailable once it's gone."""
    coordinator = mock_config_entry.runtime_data
    new_output = replace(FIXTURE_AUDIO.outputs[0], id="new_sink", name="Speakers")

    await coordinator.async_handle_module(
        Module.AUDIO,
        replace(FIXTURE_AUDIO, outputs=[*FIXTURE_AUDIO.outputs, new_output]),
    )
    await hass.async_block_till_done()

    assert hass.states.get("media_player.hostname_speakers_output")

    await coordinator.async_handle_module(
        Module.AUDIO, replace(FIXTURE_AUDIO, outputs=[])
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get("media_player.hostname_speakers_output"))
    assert state.state == STATE_UNAVAILABLE
    assert (state := hass.states.get(OUTPUT_ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("entity_id", "service", "service_data", "client_method", "message"),
    [
        pytest.param(
            ENTITY_ID,
            MediaPlayerService.MEDIA_SEEK,
            {MediaPlayerServiceArgument.SEEK_POSITION: 42},
            "media_control",
            "Failed to control the media player: Not supported",
            id="media",
        ),
        pytest.param(
            OUTPUT_ENTITY_ID,
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.3},
            "audio_control",
            "Failed to control audio device Headphones: Not supported",
            id="audio",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_control_error(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
    entity_id: str,
    service: str,
    service_data: dict[str, Any],
    client_method: str,
    message: str,
) -> None:
    """Test an error from System Bridge raises."""
    getattr(mock_websocket_client, client_method).return_value = Response(
        id=FIXTURE_REQUEST_ID,
        type=EventType.ERROR,
        message="Not supported",
        data={},
    )

    with pytest.raises(HomeAssistantError, match=message):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id, **service_data},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("entity_id", "service", "service_data", "client_method"),
    [
        pytest.param(
            ENTITY_ID,
            MediaPlayerService.MEDIA_PLAY,
            {},
            "media_control",
            id="media",
        ),
        pytest.param(
            OUTPUT_ENTITY_ID,
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
            "audio_control",
            id="audio",
        ),
    ],
)
@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(
            ConnectionClosedException("Connection is closed"), id="connection_closed"
        ),
        pytest.param(ConnectionResetError, id="connection_reset"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_control_connection_closed(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
    entity_id: str,
    service: str,
    service_data: dict[str, Any],
    client_method: str,
    side_effect: Exception | type[Exception],
) -> None:
    """Test a lost connection raises."""
    getattr(mock_websocket_client, client_method).side_effect = side_effect

    with pytest.raises(
        HomeAssistantError,
        match=r"A connection error occurred for TestSystem \(127\.0\.0\.1\)",
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id, **service_data},
            blocking=True,
        )


async def test_media_player_image_data_url(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test media player entity picture with a data URL thumbnail and updates."""
    b64_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    png_bytes = base64.b64decode(b64_png)
    data_url_png = f"data:image/png;base64,{b64_png}"

    coordinator = init_integration.runtime_data
    await coordinator.async_handle_module(
        Module.MEDIA,
        Media(
            title="Test Song",
            thumbnail=data_url_png,
        ),
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    entity_picture = state.attributes.get("entity_picture")
    assert entity_picture is not None
    assert entity_picture.startswith(f"/api/media_player_proxy/{ENTITY_ID}?")

    client = await hass_client_no_auth()
    resp = await client.get(entity_picture)
    assert resp.status == HTTPStatus.OK
    assert resp.headers["Content-Type"] == "image/png"
    assert await resp.read() == png_bytes

    # Update with a different thumbnail (JPEG) and verify cache token and image change
    b64_jpeg = (
        "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP///////////////////////////////////"
        "///////////////////////////////////////////////////wgALCAABAAEBAREA"
        "/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA="
    )
    jpeg_bytes = base64.b64decode(b64_jpeg)
    data_url_jpeg = f"data:image/jpeg;base64,{b64_jpeg}"

    await coordinator.async_handle_module(
        Module.MEDIA,
        Media(
            title="Another Song",
            thumbnail=data_url_jpeg,
        ),
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    entity_picture_updated = state.attributes.get("entity_picture")
    assert entity_picture_updated is not None
    assert entity_picture_updated != entity_picture

    cache_1 = parse_qs(urlsplit(entity_picture).query)["cache"][0]
    cache_2 = parse_qs(urlsplit(entity_picture_updated).query)["cache"][0]
    assert cache_1 != cache_2

    resp = await client.get(entity_picture_updated)
    assert resp.status == HTTPStatus.OK
    assert resp.headers["Content-Type"] == "image/jpeg"
    assert await resp.read() == jpeg_bytes

    # Update with thumbnail cleared and verify entity_picture is removed
    await coordinator.async_handle_module(
        Module.MEDIA,
        Media(
            title="Track Without Artwork",
            thumbnail=None,
        ),
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes.get("entity_picture") is None


async def test_media_player_image_http_url(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test media player entity picture with an HTTP URL thumbnail."""
    coordinator = init_integration.runtime_data
    await coordinator.async_handle_module(
        Module.MEDIA,
        Media(
            title="Test Song",
            thumbnail="https://example.com/cover.jpg",
        ),
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    entity_picture = state.attributes.get("entity_picture")
    assert entity_picture is not None
    assert entity_picture.startswith(f"/api/media_player_proxy/{ENTITY_ID}?")

    client = await hass_client_no_auth()
    with patch(
        "homeassistant.components.media_player.MediaPlayerEntity.async_get_media_image",
        return_value=(b"image_bytes", "image/jpeg"),
    ) as mock_get_image:
        resp = await client.get(entity_picture)
        assert resp.status == HTTPStatus.OK
        assert resp.headers["Content-Type"] == "image/jpeg"
        assert await resp.read() == b"image_bytes"
        mock_get_image.assert_called_once()


@pytest.mark.parametrize(
    "thumbnail",
    [
        pytest.param("data:text/plain;base64,aGVsbG8=", id="unsupported_mime"),
        pytest.param("data:image/png;base64,invalid!@#$", id="invalid_base64"),
        pytest.param("data:image/png,not_base64", id="missing_base64"),
        pytest.param("invalid_string", id="invalid_string"),
        pytest.param(None, id="none"),
    ],
)
async def test_media_player_image_invalid_or_none(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    thumbnail: str | None,
) -> None:
    """Test media player entity picture is absent for invalid thumbnails."""
    coordinator = init_integration.runtime_data
    await coordinator.async_handle_module(
        Module.MEDIA,
        Media(
            title="Test Song",
            thumbnail=thumbnail,
        ),
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert "entity_picture" not in state.attributes

    client = await hass_client()
    resp = await client.get(f"/api/media_player_proxy/{ENTITY_ID}")
    assert resp.status == HTTPStatus.NOT_FOUND


@pytest.mark.usefixtures("init_integration")
async def test_media_player_image_follows_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test media player artwork follows the selected player source."""
    b64_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    png_bytes = base64.b64decode(b64_png)
    data_url_png = f"data:image/png;base64,{b64_png}"

    coordinator = mock_config_entry.runtime_data
    vlc = replace(FIXTURE_MEDIA.players[0], thumbnail=None)
    spotify = replace(
        vlc,
        id="spotify",
        name="Spotify",
        title="Spotify Song",
        thumbnail=data_url_png,
    )
    await coordinator.async_handle_module(
        Module.MEDIA,
        replace(FIXTURE_MEDIA, thumbnail=None, players=[vlc, spotify]),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes.get("entity_picture") is None

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "Spotify"},
        blocking=True,
    )

    assert (state := hass.states.get(ENTITY_ID))
    entity_picture = state.attributes.get("entity_picture")
    assert entity_picture is not None
    assert entity_picture.startswith(f"/api/media_player_proxy/{ENTITY_ID}?")

    client = await hass_client_no_auth()
    resp = await client.get(entity_picture)
    assert resp.status == HTTPStatus.OK
    assert resp.headers["Content-Type"] == "image/png"
    assert await resp.read() == png_bytes

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.SOURCE: "Automatic",
        },
        blocking=True,
    )

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes.get("entity_picture") is None
