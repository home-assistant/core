"""Coordinator for the Hikvision integration."""

from datetime import timedelta
import logging
from time import monotonic
from typing import TYPE_CHECKING, override
from xml.etree.ElementTree import ParseError

from pyhik.hikvision import HikCamera
import requests

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

if TYPE_CHECKING:
    from . import HikvisionConfigEntry

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=2)

# pyHik retries a refused event stream this rarely too: trying rejected
# credentials more often can lock the account.
AUTH_FAILED_RETRY_SECONDS = 1800

# Every camera of the device reports the same dropped event stream
REFRESH_DELAY_SECONDS = 1


class HikvisionReachabilityCoordinator(DataUpdateCoordinator[None]):
    """Track whether the device answers while its event stream is down.

    Some devices refuse the event stream but still serve video, so a dropped
    stream alone does not mean the cameras are gone.
    """

    config_entry: HikvisionConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: HikvisionConfigEntry, camera: HikCamera
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=REFRESH_DELAY_SECONDS, immediate=False
            ),
            always_update=False,
        )
        self._camera = camera
        self._auth_retry_at = 0.0

    @callback
    def async_handle_stream_update(self) -> None:
        """Check the device when its event stream drops."""
        if self._camera.stream_connected:
            # The device accepted the credentials again
            self._auth_retry_at = 0.0
            return
        self.config_entry.async_create_task(self.hass, self.async_request_refresh())

    @override
    async def _async_update_data(self) -> None:
        """Check the device, unless the event stream already proves it is up."""
        if self._camera.stream_connected:
            self._auth_retry_at = 0.0
            return
        # Stream notifications request a check too, so the wait is enforced here
        if (wait := self._auth_retry_at - monotonic()) > 0:
            # The coordinator schedules from the current whole second, so without
            # the extra second the next run could be due already
            raise UpdateFailed(
                "The device rejected the credentials", retry_after=wait + 1
            )
        try:
            info = await self.hass.async_add_executor_job(self._camera.get_device_info)
        except (requests.exceptions.RequestException, ParseError) as err:
            raise UpdateFailed(f"Error communicating with the device: {err}") from err
        if self._camera.auth_failed:
            self._auth_retry_at = monotonic() + AUTH_FAILED_RETRY_SECONDS
            raise UpdateFailed(
                "The device rejected the credentials",
                retry_after=AUTH_FAILED_RETRY_SECONDS,
            )
        if info is None:
            raise UpdateFailed("The device did not return its device information")
