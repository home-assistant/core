"""Update entities for the Marketplace."""

from datetime import timedelta
from typing import Any, override

import probatio

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .base import MarketplaceConfigEntry
from .const import DOMAIN, RELEASE_LIMIT, SIGNAL_REPOSITORY_INSTALLED
from .entity import RepositoryEntity
from .enums import MarketplaceSignal, RepositoryCategory
from .exceptions import (
    GitHubAnonymousRateLimitError,
    GitHubRateLimitError,
    MarketplaceError,
)
from .repositories.base import Repository
from .utils.logger import LOGGER
from .utils.validate import valid_ref

# Installs write to disk and reload integrations, one at a time. Refreshes go
# one at a time too, so a rate limit stops them at the first refusal.
PARALLEL_UPDATES = 1

# GitHub's rate limits reset within the hour
GITHUB_RATE_LIMIT_WINDOW = timedelta(hours=1)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MarketplaceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Setup update platform."""
    marketplace = entry.runtime_data
    async_add_entities(
        RepositoryUpdateEntity(marketplace=marketplace, repository=repository)
        for repository in marketplace.repositories.list_installed
    )

    @callback
    def _async_add_installed(repository: Repository) -> None:
        async_add_entities(
            [RepositoryUpdateEntity(marketplace=marketplace, repository=repository)]
        )

    entry.async_on_unload(
        async_dispatcher_connect(
            hass, SIGNAL_REPOSITORY_INSTALLED, _async_add_installed
        )
    )


class RepositoryUpdateEntity(RepositoryEntity, UpdateEntity):
    """Update entity for an installed repository."""

    # Updating is what the device of a repository is for, it carries the name
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.SPECIFIC_VERSION
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        # Without the catalog or GitHub, the versions it shows are old news
        return super().available and not self.marketplace.is_unreachable(
            self.repository
        )

    @property
    @override
    def latest_version(self) -> str:
        """Return latest version of the entity."""
        return self.repository.display_available_version

    @property
    @override
    def release_url(self) -> str:
        """Return the URL of the release page."""
        if self.repository.display_version_or_commit == "commit":
            return f"https://github.com/{self.repository.data.full_name}"
        return f"https://github.com/{self.repository.data.full_name}/releases/tag/{self.latest_version}"

    @property
    @override
    def installed_version(self) -> str:
        """Return installed version of the entity."""
        return self.repository.display_installed_version

    @property
    @override
    def entity_picture(self) -> str | None:
        """Return the entity picture to use in the frontend."""
        if (
            self.repository.data.category != RepositoryCategory.INTEGRATION
            or self.repository.data.domain is None
        ):
            return None

        # Served by Home Assistant, which prefers the icon an integration ships
        return f"/api/brands/integration/{self.repository.data.domain}/icon.png"

    @override
    async def async_update(self) -> None:
        """Refresh the repository, Check for updates asks every entity in turn."""
        # An install reads the manifest and tree of its archive, not a refreshed one
        async with self.marketplace.filesystem_lock:
            # Once GitHub refused, the rest wait for the limit to reset
            if (
                refused_at := self.marketplace.github_refused_at
            ) and dt_util.utcnow() - refused_at < GITHUB_RATE_LIMIT_WINDOW:
                self.repository.logger.debug(
                    "%s Not refreshed, GitHub refused a request for the rate limit at %s",
                    self.repository.string,
                    refused_at,
                )
                return

            try:
                await self.repository.update_repository(ignore_issues=True, force=True)
            except GitHubRateLimitError:
                # Kept in github_refused_at, the rest skip their refresh until it resets
                self.repository.logger.info(
                    "%s GitHub refused the request for the rate limit",
                    self.repository.string,
                )
            except MarketplaceError as exception:
                # Not reaching GitHub was told once, when the repository was not reached
                if self.repository.unreachable:
                    self.repository.logger.debug(
                        "%s %s", self.repository.string, exception
                    )
                else:
                    self.repository.logger.error(
                        "%s %s", self.repository.string, exception
                    )
            # A manifest that is no JSON object raises ValueError
            except ValueError as exception:
                self.repository.logger.error("%s %s", self.repository.string, exception)

    @override
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install an update."""
        if version is not None:
            try:
                valid_ref(version)
            except probatio.Invalid as exception:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_version",
                    translation_placeholders={"version": version},
                ) from exception

        user_id = self._context.user_id if self._context else None

        # Automations and scripts run without a user, someone has to have read it
        if user_id is None:
            warning_accepted = bool(self.marketplace.warning_acceptances)
        else:
            warning_accepted = self.marketplace.warning_accepted(user_id)

        if not warning_accepted:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="warning_not_accepted",
            )

        to_install = version or self.latest_version
        if to_install == self.installed_version:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="version_already_installed",
                translation_placeholders={
                    "repository": self.repository.data.full_name,
                    "version": self.installed_version,
                },
            )

        try:
            await self.repository.async_install_repository(ref=to_install)
        except GitHubAnonymousRateLimitError as exception:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="github_rate_limited",
            ) from exception
        except MarketplaceError as exception:
            # What the error says is translated already
            if exception.translation_key:
                raise
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="install_failed",
                translation_placeholders={
                    "error": str(exception),
                    "repository": self.repository.data.full_name,
                },
            ) from exception

    @override
    async def async_release_notes(self) -> str | None:
        """Return the release notes."""
        if self.repository.pending_restart:
            return None

        releases = self.repository.releases.objects
        if self.latest_version not in self.repository.data.published_tags:
            # The notes are best effort, the releases known already still help.
            # They only tell, what the update installs stays as it is.
            try:
                if fetched := await self.repository.get_releases(
                    prerelease=self.repository.data.show_beta,
                    returnlimit=RELEASE_LIMIT,
                ):
                    releases = fetched
            except MarketplaceError as exception:
                LOGGER.debug(
                    "Could not get the releases of %s: %s",
                    self.repository.data.full_name,
                    exception,
                )

        # A newer release than the one on offer is not what the update installs
        tags = [release.tag_name for release in releases]
        if self.latest_version in tags:
            releases = releases[tags.index(self.latest_version) :]

        release_notes = ""
        # Compile release notes from installed version up to the latest
        if self.installed_version in (release.tag_name for release in releases):
            for release in releases:
                if release.tag_name == self.installed_version:
                    break
                release_notes += f"# {release.tag_name}"
                if release.tag_name != release.name:
                    release_notes += f"  - {release.name}"
                release_notes += f"\n\n{release.body}"
                release_notes += "\n\n---\n\n"
        elif releases:
            release_notes += releases[0].body

        return release_notes.replace("\n#", "\n\n#")

    @override
    async def async_added_to_hass(self) -> None:
        """Register for status events."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                MarketplaceSignal.REPOSITORY_INSTALL_PROGRESS,
                self._update_install_progress,
            )
        )

    @callback
    def _update_install_progress(self, data: dict[str, Any]) -> None:
        """Update the install progress."""
        if data["repository"] != self.repository.data.full_name:
            return
        self._update_in_progress(progress=data["progress"])

    @callback
    def _update_in_progress(self, progress: int | bool) -> None:
        """Update the install progress."""
        self._attr_in_progress = progress is not False
        self._attr_update_percentage = progress if progress is not False else None
        self.async_write_ha_state()
