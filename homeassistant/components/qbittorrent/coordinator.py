"""The QBittorrent coordinator."""

from datetime import timedelta
import logging
from typing import override

from qbittorrentapi import (
    APIConnectionError,
    Client,
    Forbidden403Error,
    LoginFailed,
    SyncMainDataDictionary,
    TorrentInfoList,
    Unauthorized401Error,
)
from qbittorrentapi.torrents import TorrentStatusesT

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN
from .helpers import is_login_rejected

_LOGGER = logging.getLogger(__name__)

type QBittorrentConfigEntry = ConfigEntry[QBittorrentDataCoordinator]


class QBittorrentDataCoordinator(DataUpdateCoordinator[SyncMainDataDictionary]):
    """Coordinator for updating QBittorrent data."""

    config_entry: QBittorrentConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: QBittorrentConfigEntry, client: Client
    ) -> None:
        """Initialize coordinator."""
        self.client = client
        self._is_alternative_mode_enabled = False
        # self.main_data: dict[str, int] = {}
        self.total_torrents: dict[str, int] = {}
        self.active_torrents: dict[str, int] = {}
        self.inactive_torrents: dict[str, int] = {}
        self.paused_torrents: dict[str, int] = {}
        self.seeding_torrents: dict[str, int] = {}
        self.started_torrents: dict[str, int] = {}

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=30),
        )

    @override
    async def _async_update_data(self) -> SyncMainDataDictionary:
        try:
            data, speed_limits_mode = await self.hass.async_add_executor_job(
                self._fetch_data
            )
        except (LoginFailed, Forbidden403Error, Unauthorized401Error) as exc:
            if is_login_rejected(self.config_entry.data, exc):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="login_error"
                ) from exc
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="login_error"
            ) from exc
        except APIConnectionError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from exc
        self._is_alternative_mode_enabled = speed_limits_mode == "1"
        return data

    def _fetch_data(self) -> tuple[SyncMainDataDictionary, str]:
        """Fetch the main data and the speed limits mode."""
        return (
            self.client.sync_maindata(),
            self.client.transfer_speed_limits_mode(),
        )

    def set_alt_speed_enabled(self, is_enabled: bool) -> None:
        """Set the alternative speed mode."""
        self.client.transfer_toggle_speed_limits_mode(is_enabled)

    def toggle_alt_speed_enabled(self) -> None:
        """Toggle the alternative speed mode."""
        self.client.transfer_toggle_speed_limits_mode()

    def get_alt_speed_enabled(self) -> bool:
        """Get the alternative speed mode."""
        return self._is_alternative_mode_enabled

    async def get_torrents(self, torrent_filter: TorrentStatusesT) -> TorrentInfoList:
        """Async method to get QBittorrent torrents."""
        try:
            torrents = await self.hass.async_add_executor_job(
                lambda: self.client.torrents_info(torrent_filter)
            )
        except (LoginFailed, Forbidden403Error, Unauthorized401Error) as exc:
            if is_login_rejected(self.config_entry.data, exc):
                self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="login_error"
            ) from exc
        except APIConnectionError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from exc

        return torrents
