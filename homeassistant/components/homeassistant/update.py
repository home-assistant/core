"""Home Assistant Core update notifications for Container installations."""

from datetime import timedelta
import logging
from typing import Any, override

from aiohttp import ClientError, ClientTimeout
from awesomeversion import AwesomeVersion, AwesomeVersionStrategy

from homeassistant.components.update import UpdateEntity
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import CONTAINER_CORE_UPDATE_UNIQUE_ID

_LOGGER = logging.getLogger(__name__)
VERSION_URL = "https://version.home-assistant.io/{channel}.json"
UPDATE_INTERVAL = timedelta(hours=1)
CONTAINER_UPDATE_INSTRUCTIONS = (
    "https://www.home-assistant.io/common-tasks/container/#update"
)


def release_channel(version: str) -> str:
    """Return the official update channel matching the running release."""
    parsed = AwesomeVersion(version)
    if parsed.dev:
        return "dev"
    if parsed.alpha or parsed.beta or parsed.modifier_type == "rc":
        return "beta"
    return "stable"


class CoreVersionCoordinator(DataUpdateCoordinator[str]):
    """Fetch the same version data published for Supervisor."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize Core version checks."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=None,
            name="Home Assistant Core version",
            update_interval=UPDATE_INTERVAL,
        )
        self.channel = release_channel(HA_VERSION)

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


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up a Core update entity without creating a configuration entry."""
    coordinator = CoreVersionCoordinator(hass)
    await coordinator.async_refresh()
    async_add_entities([ContainerCoreUpdateEntity(coordinator)])


class ContainerCoreUpdateEntity(
    CoordinatorEntity[CoreVersionCoordinator], UpdateEntity
):
    """Show available updates without managing the container."""

    _attr_name = "Home Assistant Core"
    _attr_unique_id = CONTAINER_CORE_UPDATE_UNIQUE_ID
    _attr_title = "Home Assistant Core"
    _attr_release_summary = (
        "Home Assistant Container updates are managed externally. "
        f"[How to update]({CONTAINER_UPDATE_INSTRUCTIONS})"
    )

    @property
    @override
    def suggested_object_id(self) -> str:
        """Match the Home Assistant OS Core update entity ID."""
        return "home_assistant_core_update"

    @property
    @override
    def installed_version(self) -> str:
        """Return the running Home Assistant version."""
        return HA_VERSION

    @property
    @override
    def latest_version(self) -> str | None:
        """Return the newest offered version."""
        return self.coordinator.data

    @property
    @override
    def release_url(self) -> str:
        """Return the corresponding release announcement."""
        version = AwesomeVersion(self.latest_version or HA_VERSION)
        if version.dev:
            return "https://github.com/home-assistant/core/commits/dev"
        subdomain = "rc" if release_channel(str(version)) == "beta" else "www"
        return f"https://{subdomain}.home-assistant.io/latest-release-notes/"
