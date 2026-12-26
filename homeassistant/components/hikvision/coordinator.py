"""Coordinator for the Hikvision integration."""

from datetime import timedelta
import logging
from typing import TYPE_CHECKING, override
from xml.etree.ElementTree import ParseError

from pyhik.hikvision import HikCamera
import requests

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

if TYPE_CHECKING:
    from . import HikvisionConfigEntry

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=2)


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
            always_update=False,
        )
        self._camera = camera

    @override
    async def _async_update_data(self) -> None:
        """Check the device, unless the event stream already proves it is up."""
        if self._camera.stream_connected:
            return
        try:
            info = await self.hass.async_add_executor_job(self._camera.get_device_info)
        except (requests.exceptions.RequestException, ParseError) as err:
            raise UpdateFailed(f"Error communicating with the device: {err}") from err
        if info is None:
            raise UpdateFailed("The device did not return its device information")
