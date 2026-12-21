"""Support for update entities of a Pi-hole system."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from hole import Hole

from homeassistant.components.update import (
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PiHoleConfigEntry, PiHoleUpdateCoordinator
from .entity import PiHoleEntity


@dataclass(frozen=True, kw_only=True)
class PiHoleUpdateEntityDescription(UpdateEntityDescription):
    """Describes PiHole update entity."""

    installed_version: Callable[[Hole], str | None] = lambda api: None
    latest_version: Callable[[Hole], str | None] = lambda api: None
    has_update: Callable[[Hole], bool | None] = lambda api: None
    release_base_url: str | None = None
    github_repo: str | None = None
    title: str | None = None


UPDATE_ENTITY_TYPES: tuple[PiHoleUpdateEntityDescription, ...] = (
    PiHoleUpdateEntityDescription(
        key="core_update_available",
        translation_key="core_update_available",
        title="Pi-hole Core",
        entity_category=EntityCategory.DIAGNOSTIC,
        installed_version=lambda api: api.core_current,
        latest_version=lambda api: api.core_latest,
        has_update=lambda api: api.core_update,
        release_base_url="https://github.com/pi-hole/pi-hole/releases/tag",
        github_repo="pi-hole/pi-hole",
    ),
    PiHoleUpdateEntityDescription(
        key="web_update_available",
        translation_key="web_update_available",
        title="Pi-hole Web interface",
        entity_category=EntityCategory.DIAGNOSTIC,
        installed_version=lambda api: api.web_current,
        latest_version=lambda api: api.web_latest,
        has_update=lambda api: api.web_update,
        # Canonical web UI repository (AdminLTE redirects here).
        release_base_url="https://github.com/pi-hole/web/releases/tag",
        github_repo="pi-hole/web",
    ),
    PiHoleUpdateEntityDescription(
        key="ftl_update_available",
        translation_key="ftl_update_available",
        title="Pi-hole FTL DNS",
        entity_category=EntityCategory.DIAGNOSTIC,
        installed_version=lambda api: api.ftl_current,
        latest_version=lambda api: api.ftl_latest,
        has_update=lambda api: api.ftl_update,
        release_base_url="https://github.com/pi-hole/FTL/releases/tag",
        github_repo="pi-hole/FTL",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PiHoleConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Pi-hole update entities."""
    name = entry.title
    hole_data = entry.runtime_data

    async_add_entities(
        PiHoleUpdateEntity(
            hole_data.api,
            hole_data.coordinator,
            name,
            entry.entry_id,
            description,
        )
        for description in UPDATE_ENTITY_TYPES
    )


class PiHoleUpdateEntity(PiHoleEntity, UpdateEntity):
    """Representation of a Pi-hole update entity."""

    entity_description: PiHoleUpdateEntityDescription
    _attr_has_entity_name = True
    _attr_supported_features = UpdateEntityFeature.RELEASE_NOTES

    def __init__(
        self,
        api: Hole,
        coordinator: PiHoleUpdateCoordinator,
        name: str,
        server_unique_id: str,
        description: PiHoleUpdateEntityDescription,
    ) -> None:
        """Initialize a Pi-hole update entity."""
        super().__init__(api, coordinator, name, server_unique_id)
        self.entity_description = description

        self._attr_unique_id = f"{self._server_unique_id}/{description.key}"
        self._attr_title = description.title

    @property
    @override
    def installed_version(self) -> str | None:
        """Version installed and in use."""
        if isinstance(self.api.versions, dict):
            return self.entity_description.installed_version(self.api)
        return None

    @property
    @override
    def latest_version(self) -> str | None:
        """Latest version available for install."""
        if isinstance(self.api.versions, dict):
            if self.entity_description.has_update(self.api):
                return self.entity_description.latest_version(self.api)
            return self.installed_version
        return None

    @property
    @override
    def release_url(self) -> str | None:
        """URL to the full release notes of the latest version available."""
        if self.latest_version and self.entity_description.release_base_url:
            return f"{self.entity_description.release_base_url}/{self.latest_version}"
        return None

    @override
    async def async_release_notes(self) -> str | None:
        """Return GitHub release notes for the latest version (on demand)."""
        version = self.latest_version
        repo = self.entity_description.github_repo
        if not version or not repo:
            return None
        return await self.coordinator.release_notes.async_get(repo, version)
