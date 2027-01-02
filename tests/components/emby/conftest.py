"""Common fixtures for the Emby tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from pyemby import EmbyDevice
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.emby.const import DOMAIN

from .const import ENTRY_ID, SERVER_ID, SERVER_INFO, SERVER_NAME, USER_INPUT

TV_DEVICE_ID = "a1b2c3.Emby Theater"
PHONE_DEVICE_ID = "d4e5f6.Emby for Android"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.emby.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return an Emby config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=SERVER_NAME,
        data=USER_INPUT,
        unique_id=SERVER_ID,
        entry_id=ENTRY_ID,
    )


def _mock_device(**attributes: object) -> MagicMock:
    """Return a mock pyEmby device."""
    device = MagicMock(spec=EmbyDevice)
    device.is_active = True
    for name, value in attributes.items():
        setattr(device, name, value)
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
def tv_name() -> str | None:
    """Return the name Emby reports for the TV session."""
    return "Living room TV"


@pytest.fixture
def mock_devices(tv_name: str | None) -> dict[str, MagicMock]:
    """Return the Emby client sessions the server reports."""
    return {
        TV_DEVICE_ID: _mock_device(
            name=tv_name,
            client="Emby Theater",
            app_version="3.0.20",
            state="Playing",
            username="alice",
            supports_remote_control=True,
            is_nowplaying=True,
            media_id="1234",
            media_type="Episode",
            media_runtime=2700.4,
            media_position=600.7,
            media_image_url=None,
            media_title="Pilot",
            media_season=1,
            media_series_title="Some show",
            media_episode=1,
            media_album_name=None,
            media_artist=None,
            media_album_artist=None,
        ),
        PHONE_DEVICE_ID: _mock_device(
            name="Phone",
            client="Emby for Android",
            app_version="3.4.5",
            state="Idle",
            username="bob",
            supports_remote_control=False,
            is_nowplaying=False,
            media_id=None,
            media_type=None,
            media_runtime=None,
            media_position=None,
            media_image_url=None,
            media_title=None,
            media_season=None,
            media_series_title=None,
            media_episode=None,
            media_album_name=None,
            media_artist=None,
            media_album_artist=None,
        ),
    }


@pytest.fixture
def mock_emby_server_class(mock_devices: dict[str, MagicMock]) -> Generator[MagicMock]:
    """Mock the pyEmby server class in the integration and the config flow."""
    with (
        patch("homeassistant.components.emby.EmbyServer", autospec=True) as mock_class,
        patch("homeassistant.components.emby.config_flow.EmbyServer", new=mock_class),
    ):
        server = mock_class.return_value
        server.get_server_info.return_value = SERVER_INFO
        server.devices = mock_devices
        server.connected = True
        yield mock_class


@pytest.fixture
def mock_emby_server(mock_emby_server_class: MagicMock) -> MagicMock:
    """Return the mocked pyEmby server."""
    return mock_emby_server_class.return_value
