"""Read-only Home Assistant Core updates for Container installations."""

from typing import override

from awesomeversion import AwesomeVersion

from homeassistant.components.update import UpdateEntity, UpdateEntityDescription
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import VersionConfigEntry
from .entity import VersionEntity

CONTAINER_UPDATE_INSTRUCTIONS = (
    "https://www.home-assistant.io/common-tasks/container/#update"
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VersionConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Container Core update entity."""
    async_add_entities(
        [
            VersionCoreUpdateEntity(
                coordinator=entry.runtime_data,
                entity_description=UpdateEntityDescription(key="core", name="Update"),
            )
        ]
    )


class VersionCoreUpdateEntity(VersionEntity, UpdateEntity):
    """Notify about available Core updates without offering installation."""

    _attr_has_entity_name = True
    _attr_device_info = DeviceInfo(
        name="Home Assistant Core",
        identifiers={(DOMAIN, "core_container")},
        manufacturer="Home Assistant",
        entry_type=DeviceEntryType.SERVICE,
    )
    _attr_title = "Home Assistant Core"
    _attr_release_summary = (
        "Home Assistant Container updates are managed externally. "
        f"[How to update]({CONTAINER_UPDATE_INSTRUCTIONS})"
    )

    @property
    @override
    def installed_version(self) -> str:
        """Return the currently running version."""
        return HA_VERSION

    @property
    @override
    def latest_version(self) -> str | None:
        """Return the latest version on the current release channel."""
        return self.coordinator.version

    @property
    @override
    def release_url(self) -> str:
        """Return the official Core release notes."""
        version = AwesomeVersion(self.latest_version or HA_VERSION)
        if version.dev:
            return "https://github.com/home-assistant/core/commits/dev"
        subdomain = "rc" if version.beta else "www"
        return f"https://{subdomain}.home-assistant.io/latest-release-notes/"

    @property
    @override
    def entity_picture(self) -> str:
        """Use the Home Assistant icon rather than the Version integration icon."""
        return "/api/brands/integration/homeassistant/icon.png?placeholder=no"
