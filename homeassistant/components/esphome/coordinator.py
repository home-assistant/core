"""Coordinator to interact with an ESPHome dashboard."""

import asyncio
from datetime import timedelta
import logging
from typing import override

from awesomeversion import AwesomeVersion
from esphome_dashboard_api import ConfiguredDevice, ESPHomeDashboardAPI

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import (
    REQUEST_REFRESH_DEFAULT_COOLDOWN,
    REQUEST_REFRESH_DEFAULT_IMMEDIATE,
    DataUpdateCoordinator,
)

_LOGGER = logging.getLogger(__name__)

MIN_VERSION_SUPPORTS_UPDATE = AwesomeVersion("2023.1.0")
MIN_VERSION_SUPPORTS_BUILD_QUEUE = AwesomeVersion("2026.6.0")
REFRESH_INTERVAL = timedelta(minutes=5)


class ESPHomeDashboardCoordinator(DataUpdateCoordinator[dict[str, ConfiguredDevice]]):
    """Class to interact with the ESPHome dashboard."""

    def __init__(self, hass: HomeAssistant, addon_slug: str, url: str) -> None:
        """Initialize the dashboard coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=None,
            name="ESPHome Dashboard",
            update_interval=REFRESH_INTERVAL,
            always_update=False,
            # A slow dashboard must not block startup
            request_refresh_debouncer=Debouncer(
                hass,
                _LOGGER,
                cooldown=REQUEST_REFRESH_DEFAULT_COOLDOWN,
                immediate=REQUEST_REFRESH_DEFAULT_IMMEDIATE,
                background=True,
            ),
        )
        self.addon_slug = addon_slug
        self.url = url
        self.api = ESPHomeDashboardAPI(url, async_get_clientsession(hass))
        self.supports_update: bool | None = None
        self.supports_build_queue = False

    @override
    async def _async_update_data(self) -> dict[str, ConfiguredDevice]:
        """Fetch device data."""
        devices = await self.api.get_devices()
        configured_devices = devices["configured"]

        if configured_devices and (
            current_version := configured_devices[0].get("current_version")
        ):
            version = AwesomeVersion(current_version)
            if self.supports_update is None:
                self.supports_update = version > MIN_VERSION_SUPPORTS_UPDATE
            # The dashboard has its own build queue since 2026.6.0
            # and can accept multiple compile requests at once
            self.supports_build_queue = version >= MIN_VERSION_SUPPORTS_BUILD_QUEUE

        return {dev["name"]: dev for dev in configured_devices}

    async def async_wait_available(self) -> None:
        """Wait until a refresh succeeds, unless the last one did."""
        if self.last_update_success:
            return
        available = asyncio.Event()

        @callback
        def _async_check_available() -> None:
            if self.last_update_success:
                available.set()

        remove_listener = self.async_add_listener(_async_check_available)
        try:
            # The dashboard may have started since the last poll
            await self.async_request_refresh()
            await available.wait()
        finally:
            remove_listener()
