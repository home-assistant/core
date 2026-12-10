"""Data update coordinators for Tasmota."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any, override

from aiogithubapi import (
    GitHubAPI,
    GitHubConnectionException,
    GitHubException,
    GitHubReleaseModel,
)
from hatasmota.mqtt import TasmotaMQTTClient

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

_LOGGER = logging.getLogger(__name__)

type TasmotaConfigEntry = ConfigEntry[TasmotaData]


RETRY_AFTER_UPDATE_FAILURE = timedelta(minutes=30).total_seconds()


class TasmotaLatestReleaseUpdateCoordinator(DataUpdateCoordinator[GitHubReleaseModel]):
    """Data update coordinator for Tasmota latest release info.

    The latest release is only fetched while there are update entities, that is
    while at least one device runs an official release build.
    """

    config_entry: TasmotaConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: TasmotaConfigEntry) -> None:
        """Initialize the coordinator."""
        # Don't pick up GITHUB_TOKEN from the environment
        self.client = GitHubAPI(token="", session=async_get_clientsession(hass))
        super().__init__(
            hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name="Tasmota latest release",
            update_interval=timedelta(days=1),
        )

    @callback
    @override
    def async_add_listener(
        self, update_callback: CALLBACK_TYPE, context: Any = None
    ) -> Callable[[], None]:
        """Listen for data updates, and fetch the latest release for the first one."""
        first_listener = not self._listeners
        remove_listener = super().async_add_listener(update_callback, context)
        if first_listener:
            # The release check is secondary, don't let it delay adding the entity
            self.config_entry.async_create_background_task(
                self.hass,
                self.async_refresh(),
                name="Tasmota latest release refresh",
                eager_start=False,
            )
        return remove_listener

    @override
    async def _async_update_data(self) -> GitHubReleaseModel:
        """Get new data."""
        try:
            response = await self.client.repos.releases.latest("arendst/Tasmota")
        except GitHubConnectionException as ex:
            raise UpdateFailedUnreachable(
                ex, retry_after=RETRY_AFTER_UPDATE_FAILURE
            ) from ex
        except GitHubException as ex:
            raise UpdateFailed(ex, retry_after=RETRY_AFTER_UPDATE_FAILURE) from ex
        if response.data is None:
            raise UpdateFailed(
                "No data received", retry_after=RETRY_AFTER_UPDATE_FAILURE
            )
        return response.data


@dataclass
class TasmotaData:
    """Runtime data of a Tasmota config entry."""

    coordinator: TasmotaLatestReleaseUpdateCoordinator
    mqtt_client: TasmotaMQTTClient
