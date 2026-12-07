"""DataUpdateCoordinator for the LastFM integration."""

from dataclasses import dataclass
from datetime import timedelta
from typing import override

from pylast import LastFMNetwork, PyLastError, Track, WSError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_API_SECRET,
    CONF_MAIN_USER,
    CONF_SESSION_KEY,
    CONF_USERS,
    CONF_USER_SESSION_KEYS,
    DOMAIN,
    ERROR_CODE_INVALID_SESSION_KEY,
    ERROR_CODE_LOGIN_REQUIRED,
    LOGGER,
)

type LastFMConfigEntry = ConfigEntry[LastFMDataUpdateCoordinator]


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

    play_count: int
    image: str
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
        self._warned_hidden_users: set[str] = set()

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
        user = self._client.get_user(username)
        try:
            play_count = int(user.get_playcount())
            image = user.get_image()
            top_tracks = user.get_top_tracks(limit=1)
        except PyLastError as exc:
            self._raise_if_auth_failed(exc)
            if self.last_update_success:
                LOGGER.error(
                    "LastFM update for %s failed: %s",
                    username,
                    format_lastfm_error(exc),
                )
            return None
        now_playing = None
        last_tracks = []
        try:
            now_playing = user.get_now_playing()
            last_tracks = user.get_recent_tracks(limit=1)
        except PyLastError as exc:
            self._raise_if_auth_failed(exc)
            if not isinstance(exc, WSError) or exc.status != ERROR_CODE_LOGIN_REQUIRED:
                if self.last_update_success:
                    LOGGER.error(
                        "LastFM update for %s failed: %s",
                        username,
                        format_lastfm_error(exc),
                    )
                return None
            if username not in self._warned_hidden_users:
                self._warned_hidden_users.add(username)
                LOGGER.warning(
                    "LastFM user %s has hidden their recent listening information "
                    "(https://www.last.fm/settings/privacy)",
                    username,
                )
        else:
            self._warned_hidden_users.discard(username)
        top_track = None
        if len(top_tracks) > 0:
            top_track = format_track(top_tracks[0].item)
        last_track = None
        if len(last_tracks) > 0:
            last_track = format_track(last_tracks[0].track)
        return LastFMUserData(
            play_count,
            image,
            format_track(now_playing),
            top_track,
            last_track,
            self._get_cover_image(now_playing),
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

    def get_scrobble_client(self, username: str) -> LastFMNetwork | None:
        """Return an authenticated client for a user, or None if not authorized."""
        options = self.config_entry.options
        main_user = (options.get(CONF_MAIN_USER) or "").casefold()
        if username.casefold() == main_user:
            return self._client if options.get(CONF_SESSION_KEY) else None
        session_key = options.get(CONF_USER_SESSION_KEYS, {}).get(username)
        if not (api_secret := options.get(CONF_API_SECRET)) or not session_key:
            return None
        return LastFMNetwork(
            api_key=options[CONF_API_KEY],
            api_secret=api_secret,
            session_key=session_key,
        )

