"""Coordinator to interact with an ESPHome dashboard."""

from datetime import timedelta
import logging
from typing import override

from awesomeversion import AwesomeVersion
from esphome_dashboard_api import ConfiguredDevice, ESPHomeDashboardAPI

from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import discovery_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.mcp import MCPServerDiscoveryInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

MIN_VERSION_SUPPORTS_UPDATE = AwesomeVersion("2023.1.0")
MIN_VERSION_SUPPORTS_BUILD_QUEUE = AwesomeVersion("2026.6.0")
MIN_VERSION_SUPPORTS_MCP = AwesomeVersion("2026.10.0")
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
        )
        self.addon_slug = addon_slug
        self.url = url
        self.api = ESPHomeDashboardAPI(url, async_get_clientsession(hass))
        self.supports_update: bool | None = None
        self.supports_build_queue = False
        self._mcp_server_discovered = False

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
            if not self._mcp_server_discovered and version >= MIN_VERSION_SUPPORTS_MCP:
                self._mcp_server_discovered = True
                self._async_discover_mcp_server()

        return {dev["name"]: dev for dev in configured_devices}

    @callback
    def _async_discover_mcp_server(self) -> None:
        """Hand over the MCP server of the dashboard to the MCP integration."""
        discovery_flow.async_create_flow(
            self.hass,
            "mcp",
            context={"source": SOURCE_INTEGRATION_DISCOVERY},
            data=MCPServerDiscoveryInfo(
                domain=DOMAIN,
                name="ESPHome Device Builder",
                unique_id=self.addon_slug,
                # The app announces the same URL, so the user gets one discovery
                url=f"{self.url}/api/mcp",
            ),
        )
