"""Version polling for the Container Core update entity."""

from datetime import timedelta
import logging
from typing import Any, override

from aiohttp import ClientError, ClientTimeout
from awesomeversion import AwesomeVersion, AwesomeVersionStrategy

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

_LOGGER = logging.getLogger(__name__)
VERSION_URL = "https://version.home-assistant.io/{channel}.json"
UPDATE_INTERVAL = timedelta(hours=1)


def release_channel(version: AwesomeVersion) -> str:
    """Return the official update channel matching the running release."""
    if version.dev:
        return "dev"
    if version.alpha or version.beta or version.modifier_type == "rc":
        return "beta"
    return "stable"


class CoreVersionCoordinator(DataUpdateCoordinator[str]):
    """Fetch the same version data published for Supervisor."""

    def __init__(self, hass: HomeAssistant, installed_version: str) -> None:
        """Initialize Core version checks."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=None,
            name="Home Assistant Core version",
            update_interval=UPDATE_INTERVAL,
        )
        self.channel = release_channel(AwesomeVersion(installed_version))

    @override
    async def _async_update_data(self) -> str:
        """Return the latest Core version for this installation's channel."""
        try:
            async with async_get_clientsession(self.hass).get(
                VERSION_URL.format(channel=self.channel),
                timeout=ClientTimeout(total=10),
            ) as response:
                response.raise_for_status()
                data: dict[str, Any] = await response.json()
        except (ClientError, TimeoutError, ValueError) as err:
            raise UpdateFailed(
                f"Could not fetch Home Assistant versions: {err}"
            ) from err

        if not isinstance(data, dict):
            raise UpdateFailed("Invalid Home Assistant version data")

        versions = data.get("homeassistant")
        if (
            data.get("channel") != self.channel
            or not isinstance(versions, dict)
            or not isinstance(latest := versions.get("default"), str)
            or AwesomeVersion(latest).strategy is not AwesomeVersionStrategy.CALVER
        ):
            raise UpdateFailed("Invalid Home Assistant version data")

        return latest
