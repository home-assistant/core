"""DataUpdateCoordinator for the LastFM integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TypeVar, override

from pylast import LastFMNetwork, PyLastError, Track, WSError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_API_SECRET,
    CONF_SESSION_KEY,
    CONF_USERS,
    DOMAIN,
    ERROR_CODE_INVALID_SESSION_KEY,
    ERROR_CODE_LOGIN_REQUIRED,
    ERROR_CODE_PRO_REQUIRED,
    LOGGER,
)

type LastFMConfigEntry = ConfigEntry[LastFMDataUpdateCoordinator]

_T = TypeVar("_T")


def format_track(track: Track | None) -> str | None:
    """Format the track."""
    if track is None:
        return None
    return f"{track.artist} - {track.title}"


def format_lastfm_error(error: PyLastError) -> str:
    """Format a pylast error without including client credentials."""
    if isinstance(error, WSError):
        return f"{error.status}: {error.details}"
    return str(error)


@dataclass
class LastFMUserData:
    """Data holder for LastFM data."""

    play_count: int | None
    image: str | None
    now_playing: str | None
    top_track: str | None
    last_track: str | None
    now_playing_image: str | None


class LastFMDataUpdateCoordinator(DataUpdateCoordinator[dict[str, LastFMUserData]]):
    """A LastFM Data Update Coordinator."""

    config_entry: LastFMConfigEntry
    _client: LastFMNetwork

    def __init__(self, hass: HomeAssistant, config_entry: LastFMConfigEntry) -> None:
        """Initialize the LastFM data coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=30),
        )
        self._client = LastFMNetwork(
            api_key=config_entry.options[CONF_API_KEY],
            api_secret=config_entry.options.get(CONF_API_SECRET, ""),
            session_key=config_entry.options.get(CONF_SESSION_KEY, ""),
        )
        self._warned_pro_users: set[str] = set()
        self._warned_hidden_users: set[str] = set()

    def _get_read_data(
        self,
        username: str,
        description: str,
        callback: Callable[[], _T],
        *,
        allow_hidden: bool = False,
        skip_user_on_error: bool = False,
    ) -> _T | None:
        """Fetch data from a Last.fm read method."""
        try:
            return callback()
        except PyLastError as exc:
            self._raise_if_auth_failed(exc)

            if isinstance(exc, WSError):
                if exc.status == ERROR_CODE_PRO_REQUIRED:
                    if username not in self._warned_pro_users:
                        self._warned_pro_users.add(username)
                        LOGGER.warning(
                            "LastFM read access for %s requires a Pro subscription. "
                            "Scrobbling will remain available",
                            username,
                        )
                elif exc.status == ERROR_CODE_LOGIN_REQUIRED and allow_hidden:
                    if username not in self._warned_hidden_users:
                        self._warned_hidden_users.add(username)
                        LOGGER.warning(
                            "LastFM user %s has hidden their recent listening "
                            "information (https://www.last.fm/settings/privacy)",
                            username,
                        )
                elif self.last_update_success:
                    LOGGER.error(
                        "LastFM update for %s failed: %s",
                        username,
                        format_lastfm_error(exc),
                    )
            elif self.last_update_success:
                LOGGER.error(
                    "LastFM update for %s failed: %s",
                    username,
                    format_lastfm_error(exc),
                )

            if skip_user_on_error and not (
                isinstance(exc, WSError)
                and (
                    exc.status == ERROR_CODE_PRO_REQUIRED
                    or (allow_hidden and exc.status == ERROR_CODE_LOGIN_REQUIRED)
                )
            ):
                raise

            return None

    def _raise_if_auth_failed(self, error: PyLastError) -> None:
        """Raise when Last.fm rejects the stored session key."""
        if (
            self.config_entry.options.get(CONF_SESSION_KEY)
            and isinstance(error, WSError)
            and error.status == ERROR_CODE_INVALID_SESSION_KEY
        ):
            raise ConfigEntryAuthFailed from error

    @override
    async def _async_update_data(self) -> dict[str, LastFMUserData]:
        res = await self.hass.async_add_executor_job(self._get_users_data)
        if not res:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
            )
        return res

    def _get_users_data(self) -> dict[str, LastFMUserData]:
        """Fetch the data of all users."""
        res = {}
        for username in self.config_entry.options[CONF_USERS]:
            data = self._get_user_data(username)
            if data is not None:
                res[username] = data
        return res

    def _get_user_data(self, username: str) -> LastFMUserData | None:
        """Fetch the data of a Last.fm user."""
        try:
            user = self._client.get_user(username)
        except PyLastError as exc:
            self._raise_if_auth_failed(exc)
            LOGGER.error(
                "Last.fm user lookup for %s failed: %s",
                username,
                format_lastfm_error(exc),
            )
            return None

        try:
            play_count = self._get_read_data(
                username,
                "play count",
                lambda: int(user.get_playcount()),
                skip_user_on_error=True,
            )
        except PyLastError:
            return None
        image = self._get_read_data(
            username,
            "profile image",
            user.get_image,
        )
        top_tracks = self._get_read_data(
            username,
            "top tracks",
            lambda: user.get_top_tracks(limit=1),
        )
        now_playing_read_succeeded = False

        def get_now_playing() -> Track | None:
            nonlocal now_playing_read_succeeded
            result = user.get_now_playing()
            now_playing_read_succeeded = True
            return result

        now_playing = self._get_read_data(
            username,
            "now playing",
            get_now_playing,
            allow_hidden=True,
        )

        try:
            last_tracks = self._get_read_data(
                username,
                "recent tracks",
                lambda: user.get_recent_tracks(limit=1),
                allow_hidden=True,
                skip_user_on_error=True,
            )
        except PyLastError:
            return None

        if now_playing_read_succeeded and last_tracks is not None:
            self._warned_hidden_users.discard(username)

        top_track = None
        if top_tracks:
            top_track = format_track(top_tracks[0].item)

        last_track = None
        if last_tracks:
            last_track = format_track(last_tracks[0].track)

        now_playing_image = None
        if now_playing is not None:
            now_playing_image = self._get_read_data(
                username,
                "track artwork",
                lambda: self._get_cover_image(now_playing),
            )

        return LastFMUserData(
            play_count=play_count,
            image=image,
            now_playing=format_track(now_playing),
            top_track=top_track,
            last_track=last_track,
            now_playing_image=now_playing_image,
        )

    def _get_cover_image(self, track: Track | None) -> str | None:
        """Return the album art of a track."""
        if track is None:
            return None
        try:
            return track.get_cover_image()
        except IndexError:
            # pylast raises IndexError when Last.fm returns no images
            return None
