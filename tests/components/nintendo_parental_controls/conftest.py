"""Common fixtures for the Nintendo Switch parental controls tests."""

from collections.abc import Generator
from datetime import datetime, time
from unittest.mock import AsyncMock, MagicMock, patch

from pynintendoparental import NintendoParental
from pynintendoparental.application import (
    Application,
    ApplicationRegistry,
    PlayedAppUsage,
)
from pynintendoparental.device import Device
from pynintendoparental.enum import DeviceTimerMode, SafeLaunchSetting
from pynintendoparental.player import Player, PlayerRegistry
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.nintendo_parental_controls.const import DOMAIN

from .const import ACCOUNT_ID, API_TOKEN, LOGIN_URL


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mock config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={"session_token": API_TOKEN},
        unique_id=ACCOUNT_ID,
    )


@pytest.fixture
def mock_nintendo_app() -> Application:
    """Return a mocked Nintendo application."""
    mock_app = MagicMock(spec=Application)
    mock_app.application_id = "testappid"
    mock_app.name = "Test Game Name"
    mock_app.image_url = "http://example.com/image.png"
    mock_app.safe_launch_setting = SafeLaunchSetting.ALLOW
    return mock_app


@pytest.fixture
def mock_nintendo_player(mock_nintendo_app: Application) -> Player:
    """Return a mocked player."""
    # This class has no async methods
    mock = MagicMock(spec=Player)
    mock.player_id = "testplayerid"
    mock.nickname = "HA Gamer"
    mock.apps = [PlayedAppUsage(application=mock_nintendo_app, playing_time=110)]
    mock.playing_time = 110
    mock.player_image = "http://localhost/image.png"
    return mock


@pytest.fixture
def mock_nintendo_device(
    mock_nintendo_app: Application, mock_nintendo_player: Player
) -> Device:
    """Return a mocked device."""
    applications = ApplicationRegistry()
    players = PlayerRegistry()
    applications.add_application(mock_nintendo_app)
    players.add_player(mock_nintendo_player)
    mock = AsyncMock(spec=Device)
    mock.device_id = "testdevid"
    mock.name = "Home Assistant Test"
    mock.extra = {
        "firmwareVersion": {"displayedVersion": "99.99.99"},
        "serialNumber": "SN12345678",
    }
    mock.limit_time = 120
    mock.today_playing_time = 110
    mock.today_time_remaining = 10
    mock.bedtime_end = time(hour=7)
    mock.bedtime_alarm = time(hour=19)
    mock.timer_mode = DeviceTimerMode.DAILY
    mock.extra_playing_time = 30
    mock.last_sync = 1793944800.0
    mock.add_extra_time.return_value = None
    mock.set_bedtime_alarm.return_value = None
    mock.set_bedtime_end_time.return_value = None
    mock.update_max_daily_playtime.return_value = None
    mock.set_timer_mode.return_value = None
    mock.forced_termination_mode = True
    mock.model = "Test Model"
    mock.generation = "P00"
    mock.applications = applications
    mock.players = players
    mock.get_player = MagicMock(side_effect=players.get_player)
    return mock


@pytest.fixture
def mock_new_nintendo_player() -> Player:
    """Return a mocked player that is not known at setup."""
    mock = MagicMock(spec=Player)
    mock.player_id = "newplayerid"
    mock.nickname = "Sam"
    mock.apps = []
    mock.playing_time = 0
    mock.player_image = None
    return mock


@pytest.fixture
def mock_new_nintendo_device(mock_new_nintendo_player: Player) -> Device:
    """Return a mocked device that is not known at setup."""
    players = PlayerRegistry()
    players.add_player(mock_new_nintendo_player)
    mock = AsyncMock(spec=Device)
    mock.device_id = "newdevid"
    mock.name = "Second Switch"
    mock.extra = {
        "firmwareVersion": {"displayedVersion": "20.0.0"},
        "serialNumber": "SN00000002",
    }
    mock.limit_time = 60
    mock.today_playing_time = 0
    mock.today_time_remaining = 60
    mock.bedtime_end = time(hour=7)
    mock.bedtime_alarm = time(hour=20)
    mock.timer_mode = DeviceTimerMode.DAILY
    mock.extra_playing_time = None
    mock.last_sync = None
    mock.forced_termination_mode = False
    mock.model = "Switch 2"
    mock.generation = "P01"
    mock.applications = ApplicationRegistry()
    mock.players = players
    mock.get_player = MagicMock(side_effect=players.get_player)
    return mock


@pytest.fixture
def mock_nintendo_authenticator() -> Generator[MagicMock]:
    """Mock Nintendo Authenticator."""
    with (
        patch(
            "homeassistant.components.nintendo_parental_controls.Authenticator",
            autospec=True,
        ) as mock_auth_class,
        patch(
            "homeassistant.components.nintendo_parental_controls.config_flow.Authenticator",
            new=mock_auth_class,
        ),
        patch(
            "homeassistant.components.nintendo_parental_controls.coordinator.NintendoParental.update",
            return_value=None,
        ),
    ):
        mock_auth = MagicMock()
        mock_auth._id_token = API_TOKEN
        mock_auth._at_expiry = datetime(2099, 12, 31, 23, 59, 59)
        mock_auth.account_id = ACCOUNT_ID
        mock_auth.login_url = LOGIN_URL
        mock_auth.session_token = API_TOKEN
        mock_auth.async_complete_login = AsyncMock()
        mock_auth_class.return_value = mock_auth
        yield mock_auth


@pytest.fixture
def mock_nintendo_api() -> Generator[AsyncMock]:
    """Mock Nintendo API."""
    with patch(
        "homeassistant.components.nintendo_parental_controls.config_flow.Api",
        autospec=True,
    ) as mock_api_class:
        mock_api_instance = MagicMock()
        # patch async_get_account_devices as an AsyncMock
        mock_api_instance.async_get_account_devices = AsyncMock()
        mock_api_class.return_value = mock_api_instance
        yield mock_api_instance


@pytest.fixture
def mock_nintendo_client(
    mock_nintendo_device: Device, mock_nintendo_authenticator: MagicMock
) -> Generator[AsyncMock]:
    """Mock a Nintendo client."""
    # Create a mock instance with our device(s) first
    mock_client_instance = AsyncMock(spec=NintendoParental)
    mock_client_instance.devices = {"testdevid": mock_nintendo_device}
    # Now patch the NintendoParental class in the coordinator with our mock instance
    with patch(
        "homeassistant.components.nintendo_parental_controls.coordinator.NintendoParental",
        autospec=True,
    ) as mock_client_class:
        mock_client_class.return_value = mock_client_instance
        mock_client_instance.discover_devices.return_value = (
            mock_client_instance.devices
        )

        yield mock_client_instance


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.nintendo_parental_controls.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry
