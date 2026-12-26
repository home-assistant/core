"""Home Assistant Core update notifications for Container installations."""

from typing import override

from awesomeversion import AwesomeVersion

from homeassistant.components.update import UpdateEntity
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONTAINER_CORE_UPDATE_UNIQUE_ID
from .coordinator import CoreVersionCoordinator, release_channel

CONTAINER_UPDATE_INSTRUCTIONS = (
    "https://www.home-assistant.io/common-tasks/container/#update"
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up a Core update entity without creating a configuration entry."""
    coordinator = CoreVersionCoordinator(hass, HA_VERSION)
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
        subdomain = "rc" if release_channel(version) == "beta" else "www"
        return f"https://{subdomain}.home-assistant.io/latest-release-notes/"
