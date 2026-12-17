"""Tests for the Emby media player."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from pyemby import EmbyAuthError, EmbyConnectionError, EmbyDevice, EmbyError
import pytest

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_START,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

ENTITY_ID = "media_player.emby_living_room"
DEVICE_ID = "device-1"

COMMANDS = [
    pytest.param(MediaPlayerService.MEDIA_PLAY, {}, "media_play", (), id="play"),
    pytest.param(MediaPlayerService.MEDIA_PAUSE, {}, "media_pause", (), id="pause"),
    pytest.param(MediaPlayerService.MEDIA_STOP, {}, "media_stop", (), id="stop"),
    pytest.param(MediaPlayerService.MEDIA_NEXT_TRACK, {}, "media_next", (), id="next"),
    pytest.param(
        MediaPlayerService.MEDIA_PREVIOUS_TRACK, {}, "media_previous", (), id="previous"
    ),
    pytest.param(
        MediaPlayerService.MEDIA_SEEK,
        {MediaPlayerServiceArgument.SEEK_POSITION: 42},
        "media_seek",
        (42,),
        id="seek",
    ),
]


@pytest.fixture
def device_name() -> str | None:
    """Return the device name reported by Emby."""
    return "Living Room"


@pytest.fixture
def mock_device(device_name: str | None) -> MagicMock:
    """Return a mocked Emby device that supports remote control."""
    device = MagicMock(spec=EmbyDevice)
    device.name = device_name
    device.state = "Playing"
    device.supports_remote_control = True
    device.is_active = True
    device.username = "user"
    device.media_id = None
    device.media_type = None
    device.media_runtime = None
    device.media_position = None
    device.is_nowplaying = False
    device.media_image_url = None
    device.media_title = None
    device.media_season = None
    device.media_series_title = None
    device.media_episode = None
    device.media_album_name = None
    device.media_artist = None
    device.media_album_artist = None
    for command in (
        "media_play",
        "media_pause",
        "media_stop",
        "media_next",
        "media_previous",
        "media_seek",
    ):
        setattr(device, command, AsyncMock())
    return device


@pytest.fixture
def mock_emby_server_class(mock_device: MagicMock) -> Generator[MagicMock]:
    """Mock the Emby server class."""
    with patch(
        "homeassistant.components.emby.media_player.EmbyServer", autospec=True
    ) as server_class:
        server_class.return_value.devices = {DEVICE_ID: mock_device}
        server_class.return_value.connected = True
        yield server_class


@pytest.fixture
def mock_emby_server(mock_emby_server_class: MagicMock) -> MagicMock:
    """Mock the Emby server."""
    return mock_emby_server_class.return_value


async def setup_platform(hass: HomeAssistant, mock_emby_server: MagicMock) -> None:
    """Set up the Emby platform and add the mocked device."""
    assert await async_setup_component(
        hass,
        MEDIA_PLAYER_DOMAIN,
        {MEDIA_PLAYER_DOMAIN: {"platform": "emby", "api_key": "test-key"}},
    )
    await hass.async_block_till_done()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()

    new_devices_callback = mock_emby_server.add_new_devices_callback.call_args[0][0]
    new_devices_callback(None)
    await hass.async_block_till_done()


@pytest.fixture
async def setup_emby(hass: HomeAssistant, mock_emby_server: MagicMock) -> None:
    """Set up the Emby platform with a connected server."""
    await setup_platform(hass, mock_emby_server)


@pytest.mark.usefixtures("setup_emby")
async def test_availability_follows_connection(
    hass: HomeAssistant, mock_emby_server: MagicMock
) -> None:
    """Test that the entity is unavailable while the server connection is down."""
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    connection_callback = mock_emby_server.add_connection_callback.call_args[0][0]

    mock_emby_server.connected = False
    connection_callback(False)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_emby_server.connected = True
    connection_callback(True)
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING


@pytest.mark.usefixtures("setup_emby")
async def test_availability_follows_session(
    hass: HomeAssistant, mock_device: MagicMock, mock_emby_server: MagicMock
) -> None:
    """Test that the entity is unavailable while its session is inactive."""
    update_callback = mock_emby_server.add_update_callback.call_args[0][0]
    new_devices_callback = mock_emby_server.add_new_devices_callback.call_args[0][0]

    # pyEmby marks the device inactive before calling its update callback
    mock_device.is_active = False
    update_callback(DEVICE_ID)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_device.is_active = True
    new_devices_callback(None)
    update_callback(DEVICE_ID)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.PLAYING
    assert hass.states.async_entity_ids(MEDIA_PLAYER_DOMAIN) == [ENTITY_ID]


async def test_unavailable_until_connected(
    hass: HomeAssistant, mock_emby_server: MagicMock
) -> None:
    """Test that the entity is unavailable until the server connection is live."""
    mock_emby_server.connected = False
    await setup_platform(hass, mock_emby_server)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_emby")
async def test_server_created_without_loop(mock_emby_server_class: MagicMock) -> None:
    """Test that the server is created without the deprecated loop argument."""
    mock_emby_server_class.assert_called_once_with("localhost", "test-key", 8096, False)


@pytest.mark.usefixtures("setup_emby")
@pytest.mark.parametrize(
    ("device_name", "entity_id", "friendly_name"),
    [
        pytest.param("Living Room", ENTITY_ID, "Emby Living Room", id="named"),
        pytest.param(
            None, "media_player.unnamed_device", "Unnamed Device", id="unnamed"
        ),
        pytest.param("", "media_player.unnamed_device", "Unnamed Device", id="empty"),
    ],
)
async def test_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    friendly_name: str,
) -> None:
    """Test the entity name, with a fallback when Emby reports no device name."""
    assert (
        entity_registry.async_get_entity_id(MEDIA_PLAYER_DOMAIN, "emby", DEVICE_ID)
        == entity_id
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == friendly_name


@pytest.mark.usefixtures("setup_emby")
@pytest.mark.parametrize(("service", "service_data", "command", "args"), COMMANDS)
async def test_media_commands(
    hass: HomeAssistant,
    mock_device: MagicMock,
    service: str,
    service_data: dict[str, int],
    command: str,
    args: tuple[int, ...],
) -> None:
    """Test that media player commands are sent to the device."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    getattr(mock_device, command).assert_awaited_once_with(*args)


@pytest.mark.usefixtures("setup_emby")
@pytest.mark.parametrize(("service", "service_data", "command", "args"), COMMANDS)
@pytest.mark.parametrize(
    ("side_effect", "translation_key"),
    [
        pytest.param(EmbyAuthError("Unauthorized"), "invalid_auth", id="auth"),
        pytest.param(EmbyConnectionError("Timeout"), "cannot_connect", id="connection"),
        pytest.param(
            EmbyError("HTTP 404: Session not found."), "command_failed", id="refused"
        ),
    ],
)
async def test_media_command_errors(
    hass: HomeAssistant,
    mock_device: MagicMock,
    service: str,
    service_data: dict[str, int],
    command: str,
    args: tuple[int, ...],
    side_effect: EmbyError,
    translation_key: str,
) -> None:
    """Test that a failed command raises a translated HomeAssistantError."""
    getattr(mock_device, command).side_effect = side_effect

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
            blocking=True,
        )

    assert exc_info.value.translation_domain == "emby"
    assert exc_info.value.translation_key == translation_key
