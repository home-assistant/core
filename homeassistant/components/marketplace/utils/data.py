"""Data handler for the Marketplace."""

import asyncio
from collections import defaultdict
import contextlib
from datetime import UTC, datetime
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import Event, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.loader import async_get_custom_components
from homeassistant.util.json import json_loads_object

from ..const import (
    DOMAIN,
    LEGACY_HACS_REPOSITORY_ID,
    RECOVERY_ISSUE_PREFIX,
    RESTART_ISSUE_PREFIX,
    SIGNAL_REPOSITORY_INSTALLED,
)
from ..enums import (
    DisabledReason,
    MarketplaceSignal,
    MarketplaceStage,
    RecoveryResult,
    RepositoryCategory,
)
from ..migration import async_forget_retired_repositories
from ..repositories.base import (
    TOPIC_FILTER,
    Repository,
    RepositoryManifest,
    valid_string_list,
)
from .backup import backed_up_paths
from .identity import one_stored_entry_per_name
from .logger import LOGGER
from .path import is_safe
from .storage import (
    async_load_from_storage,
    async_save_to_storage,
    corrupt_copy_of_missing_file,
)
from .validate import VALID_FULL_NAME

if TYPE_CHECKING:
    from homeassistant.loader import Integration

    from ..base import MarketplaceManager

EXPORTED_BASE_DATA: tuple[tuple[str, Any], ...] = (
    ("new", False),
    ("full_name", ""),
)

EXPORTED_REPOSITORY_DATA: tuple[tuple[str, Any], ...] = (
    *EXPORTED_BASE_DATA,
    ("authors", []),
    ("category", ""),
    ("connectivity", []),
    ("description", ""),
    ("domain", None),
    ("downloads", 0),
    ("etag_repository", None),
    ("hide", False),
    ("integration_categories", []),
    ("last_updated", 0),
    ("manifest_name", None),
    ("stargazers_count", 0),
    ("topics", []),
)

EXPORTED_INSTALLED_REPOSITORY_DATA: tuple[tuple[str, Any], ...] = (
    *EXPORTED_REPOSITORY_DATA,
    ("archived", False),
    ("config_flow", False),
    ("default_branch", None),
    ("directory", None),
    ("file_name", ""),
    ("installed_commit", None),
    ("installed", False),
    ("last_commit", None),
    ("last_version", None),
    ("open_issues", 0),
    ("prerelease", None),
    ("published_tags", []),
    ("releases", False),
    ("selected_tag", None),
    ("show_beta", False),
)


class _RecoveryCandidate(NamedTuple):
    """Registration to recheck after reading the package."""

    repository: Repository
    repository_id: str
    full_name: str


class _RecoveryScan(NamedTuple):
    """Matches and existing issues to keep until their installation finishes."""

    matches: dict[str, tuple[Repository, dict[str, Any]]]
    deferred: set[str]


def _matches_repository(manifest: dict[str, Any], expected: str) -> bool:
    """Require one matching HTTPS link and no conflicting GitHub links."""
    matched = False
    for key in ("documentation", "issue_tracker"):
        link = manifest.get(key)
        if not isinstance(link, str):
            continue
        try:
            url = urlsplit(link)
        except ValueError:
            return False
        if not url.hostname or url.hostname.rstrip(".") not in (
            "github.com",
            "www.github.com",
        ):
            continue
        parts = url.path.split("/")
        if (
            url.scheme not in ("http", "https")
            or url.netloc.lower() != url.hostname
            or len(parts) < 3
            or "%" in url.path
            or "\\" in url.path
            or any(part in (".", "..") for part in parts)
        ):
            return False
        repository = f"{parts[1]}/{parts[2].removesuffix('.git')}"
        if not VALID_FULL_NAME.fullmatch(repository) or repository.lower() != expected:
            return False
        if url.scheme == "https":
            matched = True
    return matched


def _recoverable_integrations(
    root: Path,
    candidates: dict[str, _RecoveryCandidate],
    integrations: dict[str, Integration],
) -> dict[str, dict[str, Any]]:
    """Match old update entities to their original local packages."""
    if root.is_symlink():
        return {}

    recovered = {}
    for domain, candidate in candidates.items():
        if (
            (integration := integrations.get(domain)) is None
            or integration.overwrites_built_in
            or integration.version is None
        ):
            continue
        folder = integration.file_path
        manifest_path = folder / "manifest.json"
        if (
            folder.parent != root
            or folder.name != domain
            or folder.is_symlink()
            or (folder / ".git").exists()
            or manifest_path.is_symlink()
            or not manifest_path.is_file()
            or not (folder / "__init__.py").is_file()
            or (folder / "__init__.py").is_symlink()
        ):
            continue
        # The loader can still describe a package that has since been replaced.
        try:
            manifest = json_loads_object(manifest_path.read_bytes())
        except OSError, ValueError:
            continue
        manifest_name = manifest.get("name")
        if (
            manifest.get("domain") != domain
            or not isinstance(manifest.get("version"), str)
            or manifest["version"] != integration.manifest["version"]
            or not isinstance(manifest_name, str)
            or not manifest_name.strip()
        ):
            continue
        if _matches_repository(manifest, candidate.full_name):
            recovered[domain] = manifest
    return recovered


class MarketplaceData:
    """Handles the stored data of the Marketplace."""

    def __init__(self, marketplace: MarketplaceManager) -> None:
        """Initialize."""
        self.logger = LOGGER
        self.marketplace = marketplace
        self.content: dict[str, Any] = {}
        # The ids of installs that wait for a restart, known while restoring
        self._waiting_for_restart: set[str] = set()
        # Written back as they were, dropping them would lose track of installs
        self._unrestorable: dict[str, dict[str, Any]] = {}

    async def async_force_write(self, _: Event | None = None) -> None:
        """Force write."""
        await self.async_write(force=True)

    async def async_write(self, force: bool = False) -> None:
        """Write content to the storage files."""
        # Only an unloaded Marketplace stops saving, an install works while
        # GitHub is out of reach and has to be kept.
        if (
            not force
            and self.marketplace.system.disabled_reason is DisabledReason.REMOVED
        ):
            return

        self.logger.debug("Saving data")

        await async_save_to_storage(
            self.marketplace.hass,
            "common",
            # Copies, the data is encoded in the executor while the loop moves on
            {
                "archived_repositories": set(
                    self.marketplace.common.archived_repositories
                ),
                "renamed_repositories": dict(
                    self.marketplace.common.renamed_repositories
                ),
                "ignored_repositories": set(
                    self.marketplace.common.ignored_repositories
                ),
                "custom_repositories": set(self.marketplace.common.custom_repositories),
            },
        )
        await self._async_store_repositories()

    async def _async_store_repositories(self) -> None:
        """Store the repositories file, and tell the panel."""
        self.content = {}
        for repository in self.marketplace.repositories.list_all:
            if repository.data.category in self.marketplace.common.categories:
                self.async_store_repository_data(repository)
        for entry, repo_data in self._unrestorable.items():
            self.content.setdefault(entry, repo_data)

        await async_save_to_storage(self.marketplace.hass, "repositories", self.content)
        for event in (MarketplaceSignal.REPOSITORY, MarketplaceSignal.CONFIG):
            self.marketplace.async_dispatch(event, {})

    @callback
    def async_store_repository_data(self, repository: Repository) -> None:
        """Store the repository data."""
        # Copies, the data is encoded in the executor while the loop moves on
        manifest = dict(repository.repository_manifest.manifest)
        if not repository.data.installed:
            manifest.pop("name", None)
            if (name := repository.repository_manifest.name) is not None:
                manifest["name"] = name
        data: dict[str, Any] = {"repository_manifest": manifest}

        for key, default in (
            EXPORTED_INSTALLED_REPOSITORY_DATA
            if repository.data.installed
            else EXPORTED_REPOSITORY_DATA
        ):
            if (value := getattr(repository.data, key, default)) != default:
                data[key] = value.copy() if isinstance(value, list | dict) else value

        if repository.data.installed_version:
            data["version_installed"] = repository.data.installed_version
        if repository.data.installed and repository.recovered_version:
            data["recovered_version"] = repository.recovered_version
        if repository.data.last_fetched:
            data["last_fetched"] = repository.data.last_fetched.timestamp()
        # Kept for a start without the catalog, the next catalog fetch decides
        if self.marketplace.repositories.is_default(repository.data.id):
            data["default"] = True
            # What an install without the GitHub API needs, installed ones have it
            if not repository.data.installed:
                for key in ("last_version", "last_commit"):
                    if (value := getattr(repository.data, key)) is not None:
                        data[key] = value

        self.content[repository.data.id] = data

    async def _async_load(self, key: str) -> dict[str, Any] | None:
        """Load a storage file, None when it can not be read."""
        path = self.marketplace.hass.config.path(f".storage/marketplace.{key}")
        try:
            data = await async_load_from_storage(self.marketplace.hass, key)
        # The error names the file, it can be one of the custom integration too
        except HomeAssistantError as exception:
            self._log_unreadable(str(exception))
            return None
        # What the storage helper raises for a version it does not know
        except NotImplementedError:
            self._log_unreadable(f"{path} has a storage version it does not know")
            return None

        if data is None:
            return {}
        # A corrupt file is renamed by the storage helper and loads as nothing,
        # just like a missing one on a first setup. Taken as a first setup, the
        # next save would make the empty state permanent.
        if not data and (
            corrupt_copy := await self.marketplace.hass.async_add_executor_job(
                corrupt_copy_of_missing_file, path
            )
        ):
            self._log_unreadable(
                f"{path} could not be parsed and was moved to {corrupt_copy};"
                " remove that copy to start without the stored data"
            )
            return None
        if not isinstance(data, dict):
            self._log_unreadable(f"{path} does not hold an object")
            return None
        return data

    def _log_unreadable(self, reason: str) -> None:
        """Log that stored data can not be read, the reason names the file."""
        LOGGER.error(
            "Could not read the stored data of the Marketplace, restore the file"
            " from a backup - %s",
            reason,
        )

    async def restore(self) -> bool:
        """Restore saved data."""
        self.marketplace.status.new = False
        # Taken as empty, the next write would make the loss permanent
        if (common := await self._async_load("common")) is None:
            return False
        if (repositories := await self._async_load("repositories")) is None:
            return False

        repositories = {
            entry: repo_data
            for entry, repo_data in repositories.items()
            if self._is_restorable(entry, repo_data)
        }

        config_entry = self.marketplace.configuration.config_entry
        async_forget_retired_repositories(
            self.marketplace.hass, config_entry, repositories
        )

        if not common and not repositories:
            # Nothing stored, a first setup
            self.marketplace.status.new = True
            return True

        self.logger.info("Restore started")

        renamed = common.get("renamed_repositories", {})
        # A rename to a name that was renamed again is dropped, lookups take one step
        self.marketplace.common.renamed_repositories = {
            old: new for old, new in renamed.items() if new not in renamed
        }
        archived = set()
        for name in common.get("archived_repositories", []):
            if not isinstance(name, str) or not VALID_FULL_NAME.fullmatch(name):
                self.logger.warning("Skipping invalid archived repository %r", name)
                continue
            archived.add(name)
        self.marketplace.common.archived_repositories = archived
        self.marketplace.common.ignored_repositories = set(
            common.get("ignored_repositories", [])
        )
        self.marketplace.common.custom_repositories = set(
            common.get("custom_repositories", [])
        )

        repositories = one_stored_entry_per_name(repositories)

        # A reload does not load the installed code, only a restart does, and
        # a restart removes these repairs
        self._waiting_for_restart = {
            issue_id.removeprefix(RESTART_ISSUE_PREFIX).split("_", maxsplit=1)[0]
            for domain, issue_id in ir.async_get(self.marketplace.hass).issues
            if domain == DOMAIN and issue_id.startswith(RESTART_ISSUE_PREFIX)
        }

        try:
            await self.register_unknown_repositories(repositories)

            for entry, repo_data in repositories.items():
                if entry == "0":
                    self.logger.debug(
                        "Found repository with ID %s - %s",
                        entry,
                        repo_data,
                    )
                    continue
                self._async_restore_or_skip(entry, repo_data)

            await self._async_forget_deleted_installs()
            self.logger.info("Restore done")
        except Exception as exception:
            self.logger.critical("[%s] Restore failed", exception, exc_info=exception)
            return False
        return True

    def _is_restorable(self, entry: str, repo_data: Any) -> bool:
        """Return if a stored repository has the shape the Marketplace wrote."""
        if isinstance(repo_data, dict) and isinstance(repo_data.get("full_name"), str):
            return True

        self.logger.warning("Skipping stored repository %s, it is not valid", entry)
        return False

    @callback
    def _async_restore_or_skip(self, entry: str, repo_data: dict[str, Any]) -> None:
        """Restore a repository, one that can not be restored stops no others."""
        try:
            self.async_restore_repository(entry, repo_data)
        except Exception:
            self.logger.warning(
                "Skipping stored repository %s, it can not be restored",
                entry,
                exc_info=True,
            )
            self._unrestorable[entry] = repo_data
            if repository := self.marketplace.repositories.get_by_id(entry):
                self.marketplace.repositories.unregister(repository)

    def _install_path(self, repository: Repository) -> str | None:
        """Return what an installed repository has on disk, None when not known."""
        if not (local := repository.content.path.local):
            return None

        # Templates share one folder, only their file is their own
        if repository.data.category == RepositoryCategory.TEMPLATE:
            if not repository.data.file_name:
                return None
            return os.path.join(local, repository.data.file_name)

        # Without a domain, the folder of an integration is not known
        if (
            repository.data.category == RepositoryCategory.INTEGRATION
            and not repository.data.domain
        ):
            return None

        # A shared folder says nothing about the files of one repository
        if not is_safe(self.marketplace, local):
            return None

        return local

    async def _async_forget_deleted_installs(self) -> None:
        """Mark what was deleted by hand as no longer installed."""
        installed = list(self.marketplace.repositories.list_installed)

        # A symlink counts even when what it points at is not there right now,
        # for example a network share that is not mounted yet. So does a backup
        # that could not be put back yet, the next start tries it again.
        def _deleted() -> list[Repository]:
            backed_up = backed_up_paths(self.marketplace)
            return [
                repository
                for repository in installed
                if (path := self._install_path(repository)) is not None
                and not os.path.lexists(path)
                and Path(os.path.abspath(path)) not in backed_up
            ]

        for repository in await self.marketplace.hass.async_add_executor_job(_deleted):
            self.logger.info(
                "%s is no longer on disk, it is no longer installed",
                repository.data.full_name,
            )
            repository.data.installed = False
            repository.data.installed_version = None
            repository.data.installed_commit = None
            repository.recovered_version = None
            await repository.async_remove_entity_device()

    async def async_load_active_critical(self) -> set[str] | None:
        """Only a saved snapshot can establish active exclusions while offline."""
        active = await self._async_load("active_critical")
        if not active:
            return None
        names = active.get("repositories")
        if not isinstance(names, list) or not all(
            isinstance(name, str) and VALID_FULL_NAME.fullmatch(name) for name in names
        ):
            self.logger.warning(
                "Invalid saved critical list, waiting for a successful refresh"
            )
            return None
        return {name.lower() for name in names}

    @callback
    def _recovery_candidates(
        self, deferred: set[str]
    ) -> dict[str, _RecoveryCandidate] | None:
        """Return None when the scan cannot distinguish absence from missing evidence."""
        marketplace = self.marketplace
        if (
            marketplace.stage != MarketplaceStage.RUNNING
            or marketplace.configuration.config_entry.state
            is not ConfigEntryState.LOADED
            or marketplace.recovery_catalog is None
            or RepositoryCategory.INTEGRATION in marketplace.unreachable_categories
            or marketplace.ordinary_removals is None
            or marketplace.active_critical is None
        ):
            return None
        registry = er.async_get(marketplace.hass)
        entry_id = marketplace.configuration.config_entry.entry_id
        owned_domains = {
            repo.data.domain
            for repo in marketplace.repositories.list_installed
            if repo.data.category == RepositoryCategory.INTEGRATION
        }
        owned_domains.update(
            record["domain"]
            for record in self._unrestorable.values()
            if record.get("installed") and isinstance(record.get("domain"), str)
        )
        excluded = {name.lower() for name in marketplace.common.archived_repositories}
        excluded.update(
            removed.repository.lower()
            for removed in marketplace.repositories.list_removed
            if removed.repository
        )
        excluded.update(marketplace.ordinary_removals)
        excluded.update(marketplace.active_critical)
        candidates: defaultdict[str, list[_RecoveryCandidate]] = defaultdict(list)
        for entry in er.async_entries_for_config_entry(registry, entry_id):
            if entry.domain != Platform.UPDATE or entry.platform != DOMAIN:
                continue
            if (
                (row := marketplace.recovery_catalog.get(entry.unique_id)) is not None
                and (repo := marketplace.repositories.get_by_id(entry.unique_id))
                is not None
                and row["full_name"].lower() == repo.data.full_name_lower
                and row.get("domain") == repo.data.domain
                and repo.data.category == RepositoryCategory.INTEGRATION
                and not repo.data.installed
                and (repo.data.last_version or repo.data.last_commit)
                and (domain := repo.data.domain)
                and domain not in owned_domains
                and not repo.data.archived
                and repo.data.full_name_lower not in excluded
            ):
                if repo.installing:
                    deferred.add(entry.unique_id)
                candidates[domain].append(
                    _RecoveryCandidate(repo, entry.unique_id, repo.data.full_name_lower)
                )
        return {
            domain: matches[0]
            for domain, matches in candidates.items()
            if len(matches) == 1 and matches[0].repository_id not in deferred
        }

    async def _async_find_recoveries(
        self, domain: str | None = None
    ) -> _RecoveryScan | None:
        """Use the same eligibility checks before and after reading the files."""
        hass = self.marketplace.hass
        deferred: set[str] = set()
        candidates = self._recovery_candidates(deferred)
        if candidates is None:
            return None
        if domain is not None:
            candidates = {domain: candidates[domain]} if domain in candidates else {}
        if not candidates:
            return _RecoveryScan({}, deferred)

        integrations = await async_get_custom_components(hass)
        matches = await hass.async_add_executor_job(
            _recoverable_integrations,
            Path(hass.config.path("custom_components")),
            candidates,
            integrations,
        )
        current = self._recovery_candidates(deferred)
        if current is None:
            return None
        return _RecoveryScan(
            {
                key: (candidates[key].repository, manifest)
                for key, manifest in matches.items()
                if current.get(key) == candidates[key]
            },
            deferred,
        )

    async def async_offer_install_recovery(self) -> None:
        """Offer to manage matching packages, which could also be local builds."""
        marketplace = self.marketplace
        hass = marketplace.hass
        entry_id = marketplace.configuration.config_entry.entry_id
        async with marketplace.filesystem_lock:
            if (scan := await self._async_find_recoveries()) is None:
                return
            with ir.async_refresh_issues(
                hass,
                DOMAIN,
                issue_id_pattern=RECOVERY_ISSUE_PREFIX,
                config_entry_id=entry_id,
            ) as refresh:
                refresh.async_keep(
                    f"{RECOVERY_ISSUE_PREFIX}{repo_id}" for repo_id in scan.deferred
                )
                for domain, (repo, manifest) in scan.matches.items():
                    ir.async_create_issue(
                        hass,
                        DOMAIN,
                        f"{RECOVERY_ISSUE_PREFIX}{repo.data.id}",
                        config_entry_id=entry_id,
                        is_fixable=True,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="recover_install",
                        translation_placeholders={"repository": repo.data.full_name},
                        data={
                            "entry_id": entry_id,
                            "domain": domain,
                            "repository": repo.data.full_name,
                            "version": manifest["version"],
                        },
                    )

    async def async_confirm_install_recovery(
        self, repository_id: str, repository: str, domain: str, version: str
    ) -> RecoveryResult:
        """Reconnect only the installation the user agreed to manage."""
        marketplace = self.marketplace
        async with marketplace.filesystem_lock:
            scan = await self._async_find_recoveries(domain)
            if scan is None or repository_id in scan.deferred:
                return RecoveryResult.DEFERRED
            if domain not in scan.matches:
                return RecoveryResult.UNAVAILABLE
            repo, manifest = scan.matches[domain]
            if (
                repo.data.id != repository_id
                or repo.data.full_name != repository
                or manifest["version"] != version
            ):
                return RecoveryResult.UNAVAILABLE

            previous = (
                repo.content.path.local,
                repo.data.releases,
                repo.data.installed_version,
                repo.data.installed_commit,
                repo.recovered_version,
                repo.data.manifest_name,
                repo.data.config_flow,
            )
            repo.content.path.local = repo.localpath
            repo.data.installed = True
            repo.data.releases = bool(repo.data.last_version)
            repo.data.installed_version = None
            repo.data.installed_commit = None
            repo.recovered_version = version
            repo.data.manifest_name = manifest["name"]
            repo.data.config_flow = manifest.get("config_flow") is True
            try:
                await self.async_write()
            except HomeAssistantError, NotImplementedError, OSError:
                self.logger.exception(
                    "Could not save the recovered install of %s", repository
                )
                repo.data.installed = False
                (
                    repo.content.path.local,
                    repo.data.releases,
                    repo.data.installed_version,
                    repo.data.installed_commit,
                    repo.recovered_version,
                    repo.data.manifest_name,
                    repo.data.config_flow,
                ) = previous
                return RecoveryResult.DEFERRED
            async_dispatcher_send(marketplace.hass, SIGNAL_REPOSITORY_INSTALLED, repo)
            return RecoveryResult.RECOVERED

    async def register_unknown_repositories(
        self, repositories: dict[str, dict[str, Any]], category: str | None = None
    ) -> None:
        """Register the stored repositories the catalog does not list."""
        for repo_idx, (entry, repo_data) in enumerate(repositories.items()):
            repo_category = repo_data.get("category", category)
            if (
                entry in ("0", LEGACY_HACS_REPOSITORY_ID)
                or repo_category is None
                or self.marketplace.repositories.is_registered(repository_id=entry)
                # Known under another id, it takes over the new one later on
                or self.marketplace.repositories.is_registered(
                    repository_full_name=repo_data["full_name"].lower()
                )
            ):
                continue
            await self.marketplace.async_register_repository(
                repository_full_name=repo_data["full_name"],
                category=repo_category,
                check=False,
                repository_id=entry,
            )
            # Registering rarely suspends at startup, the loop gets a turn now and then
            if repo_idx % 100 == 0:
                await asyncio.sleep(0)

    @callback
    def async_restore_repository(
        self, entry: str, repository_data: dict[str, Any]
    ) -> None:
        """Restore repository."""
        if entry == LEGACY_HACS_REPOSITORY_ID:
            # The Marketplace is part of Home Assistant, it does not manage itself
            return

        repository: Repository | None = None
        if full_name := repository_data.get("full_name"):
            repository = self.marketplace.repositories.get_by_full_name(full_name)
        if not repository:
            repository = self.marketplace.repositories.get_by_id(entry)
        if not repository:
            return

        self.marketplace.async_set_repository_id(repository, entry)

        repository.data.authors = repository_data.get("authors", [])
        repository.data.description = repository_data.get("description", "")
        repository.data.downloads = repository_data.get("downloads", 0)
        repository.data.last_updated = repository_data.get("last_updated", 0)
        repository.data.etag_repository = repository_data.get("etag_repository")
        repository.data.topics = [
            topic
            for topic in repository_data.get("topics", [])
            if topic not in TOPIC_FILTER
        ]
        repository.data.domain = repository_data.get("domain")
        repository.data.integration_categories = valid_string_list(
            repository_data.get("integration_categories", [])
        )
        repository.data.connectivity = valid_string_list(
            repository_data.get("connectivity", [])
        )
        repository.data.stargazers_count = repository_data.get(
            "stargazers_count"
        ) or repository_data.get("stars", 0)
        repository.data.releases = repository_data.get("releases", False)
        repository.data.installed = repository_data.get("installed", False)
        repository.data.new = repository_data.get("new", False)
        repository.data.selected_tag = repository_data.get("selected_tag")
        repository.data.show_beta = repository_data.get("show_beta", False)
        repository.data.last_version = repository_data.get("last_version")
        repository.data.prerelease = repository_data.get("prerelease")
        repository.data.last_commit = repository_data.get("last_commit")
        repository.data.installed_version = repository_data.get("version_installed")
        repository.data.installed_commit = repository_data.get("installed_commit")
        if repository.data.installed and isinstance(
            recovered := repository_data.get("recovered_version"), str
        ):
            repository.recovered_version = recovered
        repository.data.manifest_name = repository_data.get("manifest_name")
        repository.data.config_flow = repository_data.get("config_flow", False)
        repository.pending_restart = entry in self._waiting_for_restart
        repository.data.file_name = repository_data.get(
            "file_name", repository.data.file_name
        )
        repository.data.directory = repository_data.get("directory")
        # Stored without a folder, the install went to the folder of its name then
        if repository.data.installed and not repository.data.directory:
            if repository.data.category == RepositoryCategory.PLUGIN and full_name:
                repository.data.directory = full_name.rsplit("/", maxsplit=1)[-1]
            elif (
                repository.data.category == RepositoryCategory.THEME
                and repository.data.file_name
            ):
                repository.data.directory = repository.data.file_name.replace(
                    ".yaml", ""
                )

        # Without it, the next catalog fetch takes the data over right away
        if last_fetched := repository_data.get("last_fetched"):
            with contextlib.suppress(TypeError, ValueError, OverflowError):
                repository.data.last_fetched = datetime.fromtimestamp(last_fetched, UTC)

        manifest = (
            repository_data.get("manifest")
            or repository_data.get("repository_manifest")
            or {}
        )
        repository.repository_manifest = RepositoryManifest.from_dict(
            manifest if isinstance(manifest, dict) else {},
            repository.data.full_name,
        )

        # Stored before file names were, a template names its file in hacs.json
        if (
            repository.data.category == RepositoryCategory.TEMPLATE
            and not repository.data.file_name
        ):
            repository.data.file_name = repository.repository_manifest.filename or ""

        if repository.data.prerelease == repository.data.last_version:
            repository.data.prerelease = None

        # Every removal checks it is safe again, resolving here would block
        if repository.localpath is not None:
            repository.content.path.local = repository.localpath

        if repository_data.get("default") is True:
            self.marketplace.repositories.mark_default(repository)
