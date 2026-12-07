"""The tests for lastfm."""

from threading import Event
from typing import Any
from unittest.mock import patch

from pylast import PyLastError, Track, WSError

from homeassistant.components.lastfm.const import (
    CONF_API_SECRET,
    CONF_MAIN_USER,
    CONF_SESSION_KEY,
    CONF_USER_SESSION_KEYS,
    CONF_USERS,
)
from homeassistant.components.lastfm.const import (
    DOMAIN as DOMAIN,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.helpers.typing import Undefined

API_KEY = "asdasdasdasdasd"
API_SECRET = "testapisecret"
SESSION_KEY = "testsessionkey"
NEW_SESSION_KEY = "newtestsessionkey"
USER_SESSION_KEY = "usertestsessionkey"
AUTH_TOKEN = "testauthtoken"
AUTH_URL = f"https://www.last.fm/api/auth/?api_key={API_KEY}&token={AUTH_TOKEN}"
USERNAME_1 = "testaccount1"
USERNAME_2 = "testaccount2"
LOGIN_REQUIRED_ERROR = WSError("network", "17", "Login: User required to be logged in")

CONF_DATA = {
    CONF_API_KEY: API_KEY,
    CONF_MAIN_USER: USERNAME_1,
    CONF_USERS: [USERNAME_1, USERNAME_2],
}
CONF_DATA_WITH_SESSION_KEY = {
    CONF_API_KEY: API_KEY,
    CONF_API_SECRET: API_SECRET,
    CONF_MAIN_USER: USERNAME_1,
    CONF_SESSION_KEY: SESSION_KEY,
    CONF_USERS: [USERNAME_1, USERNAME_2],
}
CONF_USER_DATA = {CONF_API_KEY: API_KEY, CONF_MAIN_USER: USERNAME_1}
CONF_USER_DATA_WITH_SECRET = {
    CONF_API_KEY: API_KEY,
    CONF_API_SECRET: API_SECRET,
    CONF_MAIN_USER: USERNAME_1,
}
CONF_DATA_WITH_USER_SESSION_KEYS = {
    **CONF_DATA_WITH_SESSION_KEY,
    CONF_USER_SESSION_KEYS: {USERNAME_2: USER_SESSION_KEY},
}
CONF_FRIENDS_DATA = {CONF_USERS: [USERNAME_2]}
COVER_IMAGE = "https://lastfm.freetls.fastly.net/i/u/300x300/cover.png"


class MockNetwork:
    """Mock _Network object for pylast."""

    def __init__(self, username: str) -> None:
        """Initialize the mock."""
        self.username = username


class MockTopTrack:
    """Mock TopTrack object for pylast."""

    def __init__(self, item: Track) -> None:
        """Initialize the mock."""
        self.item = item


class MockLastTrack:
    """Mock LastTrack object for pylast."""

    def __init__(self, track: Track) -> None:
        """Initialize the mock."""
        self.track = track


class MockUser:
    """Mock User object for pylast."""

    def __init__(
        self,
        username: str = USERNAME_1,
        now_playing_result: Track | None = None,
        thrown_error: Exception | None = None,
        recent_tracks_error: Exception | None = None,
        friends: list | Undefined = Undefined,
        recent_tracks: list[Track] | Undefined = Undefined,
        top_tracks: list[Track] | Undefined = Undefined,
    ) -> None:
        """Initialize the mock."""
        self._now_playing_result = now_playing_result
        self._thrown_error = thrown_error
        self._recent_tracks_error = recent_tracks_error
        self._friends = [] if friends is Undefined else friends
        self._recent_tracks = [] if recent_tracks is Undefined else recent_tracks
        self._top_tracks = [] if top_tracks is Undefined else top_tracks
        self.name = username

    def get_name(self) -> str:
        """Get name of the user."""
        return self.name

    def get_playcount(self) -> int:
        """Get mock play count."""
        if self._thrown_error:
            raise self._thrown_error
        return len(self._recent_tracks)

    def get_image(self) -> str:
        """Get mock image."""
        return "image"

    def get_recent_tracks(self, limit: int) -> list[MockLastTrack]:
        """Get mock recent tracks."""
        if self._recent_tracks_error:
            raise self._recent_tracks_error
        return [MockLastTrack(track) for track in self._recent_tracks]

    def get_top_tracks(self, limit: int) -> list[MockTopTrack]:
        """Get mock top tracks."""
        return [MockTopTrack(track) for track in self._recent_tracks]

    def get_now_playing(self) -> Track:
        """Get mock now playing."""
        return self._now_playing_result

    def get_friends(self) -> list[Any]:
        """Get mock friends."""
        if len(self._friends) == 0:
            raise PyLastError("network", "status", "Page not found")
        return self._friends


class BlockingUser(MockUser):
    """Pause recent-tracks validation while another flow changes the entry."""

    def __init__(self, thrown_error: Exception | None = None) -> None:
        """Initialize validation events."""
        super().__init__(thrown_error=thrown_error)
        self.validation_started = Event()
        self.validation_release = Event()

    def get_recent_tracks(self, limit: int) -> list[MockLastTrack]:
        """Wait until reconfiguration has finished before returning tracks."""
        self.validation_started.set()
        assert self.validation_release.wait(5)
        return super().get_recent_tracks(limit)


class BlockingAccountUser(BlockingUser):
    """Pause account validation during reconfiguration."""

    def get_playcount(self) -> int:
        """Wait until the entry credentials change before finishing validation."""
        self.validation_started.set()
        assert self.validation_release.wait(5)
        return super().get_playcount()


class MockSessionKeyGenerator:
    """Mock SessionKeyGenerator object for pylast."""

    def __init__(
        self,
        web_auth_url_error: Exception | None = None,
        session_key_error: Exception | None = None,
        session_key: str = SESSION_KEY,
        session_username: str = USERNAME_1,
    ) -> None:
        """Initialize the mock."""
        self.web_auth_url_error = web_auth_url_error
        self.session_key_error = session_key_error
        self.session_key = session_key
        self.session_username = session_username

    def get_web_auth_url(self) -> str:
        """Get mock web auth URL."""
        if self.web_auth_url_error:
            raise self.web_auth_url_error
        return AUTH_URL

    def get_web_auth_session_key_username(
        self, url: str, token: str = ""
    ) -> tuple[str, str]:
        """Get mock session key and username."""
        if self.session_key_error:
            raise self.session_key_error
        return self.session_key, self.session_username


def mock_track(images: list[str] | Undefined = Undefined) -> Track:
    """Return a track as returned by pylast, with its cover images."""
    return Track(
        "artist",
        "title",
        MockNetwork("lastfm"),
        info={"image": ["small", "medium", "large", COVER_IMAGE]}
        if images is Undefined
        else {"image": images},
    )


def patch_user(user: MockUser) -> MockUser:
    """Patch interface."""
    return patch("pylast.User", return_value=user)


def patch_setup_entry() -> bool:
    """Patch interface."""
    return patch("homeassistant.components.lastfm.async_setup_entry", return_value=None)
