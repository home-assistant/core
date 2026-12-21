"""Integrations that more than one installed repository holds, and their repair."""

from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .exceptions import (
    GitHubAnonymousRateLimitError,
    MarketplaceError,
    RepositoryBusyError,
)
from .repositories.integration import IntegrationRepository

if TYPE_CHECKING:
    from .base import MarketplaceManager

DUPLICATE_ISSUE_PREFIX = "duplicate_install_"


def duplicate_installs(
    marketplace: MarketplaceManager,
) -> dict[str, list[IntegrationRepository]]:
    """Return the installed integrations sharing a domain, by that domain."""
    by_domain: dict[str, list[IntegrationRepository]] = {}
    for repository in marketplace.repositories.list_installed:
        if isinstance(repository, IntegrationRepository) and repository.data.domain:
            by_domain.setdefault(repository.data.domain, []).append(repository)
    return {
        domain: repositories
        for domain, repositories in by_domain.items()
        if len(repositories) > 1
    }


@callback
def async_check_duplicate_installs(marketplace: MarketplaceManager) -> None:
    """Ask the user which repository to keep, for each domain with several.

    An install refuses a domain another installed repository has, what is
    found here was stored before, for example in what the Marketplace took
    over. Only one of them can have its files in the folder of the domain,
    and the Marketplace can not tell which one.
    """
    hass = marketplace.hass
    duplicates = duplicate_installs(marketplace)
    for domain, repositories in duplicates.items():
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{DUPLICATE_ISSUE_PREFIX}{domain}",
            # It goes with the Marketplace, the fix needs it loaded
            config_entry_id=marketplace.configuration.config_entry.entry_id,
            is_fixable=True,
            issue_domain=domain,
            severity=ir.IssueSeverity.ERROR,
            translation_key="duplicate_install",
            translation_placeholders={
                "domain": domain,
                "repositories": ", ".join(
                    sorted(repository.data.full_name for repository in repositories)
                ),
            },
            data={"domain": domain},
        )

    # One that was solved another way, for example by uninstalling
    for issue_domain, issue_id in list(ir.async_get(hass).issues):
        if (
            issue_domain == DOMAIN
            and issue_id.startswith(DUPLICATE_ISSUE_PREFIX)
            and issue_id.removeprefix(DUPLICATE_ISSUE_PREFIX) not in duplicates
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_resolve_duplicate_install(
    marketplace: MarketplaceManager, domain: str, keep_id: str
) -> IntegrationRepository:
    """Leave one repository installed for the domain, with its files on disk.

    The files on disk can be those of any of the repositories, so the one to
    keep is installed again. The others are only forgotten, the folder is the
    one the kept repository just wrote. Config entries of the domain stay,
    they run the files of the kept repository after a restart.
    """
    installs = duplicate_installs(marketplace).get(domain, [])
    keep = next(
        (repository for repository in installs if repository.data.id == keep_id), None
    )
    if keep is None:
        raise MarketplaceError(
            translation_domain=DOMAIN,
            translation_key="repository_not_installed",
            translation_placeholders={"repository": keep_id},
        )
    if domain in marketplace.domains_in_repair:
        raise RepositoryBusyError(keep.data.full_name)
    for repository in installs:
        if repository.installing:
            raise RepositoryBusyError(repository.data.full_name)

    # The install refuses a domain another installed repository has, but not
    # while the domain is repaired. The others stay installed until the files
    # of the kept one are written, a failed install changes nothing for them.
    marketplace.domains_in_repair.add(domain)
    try:
        await _async_install_again(keep)
    finally:
        marketplace.domains_in_repair.discard(domain)

    # Read again, an install of one more repository can have passed the
    # ownership check while the domain was repaired. The kept repository
    # wrote the folder last, the check is back before another install runs.
    for other in duplicate_installs(marketplace).get(domain, []):
        if other is keep:
            continue
        await other.async_forget_install()
    await marketplace.data.async_write()
    return keep


async def _async_install_again(repository: IntegrationRepository) -> None:
    """Install the version stored as installed, the newest when it is gone."""
    version = repository.data.installed_version
    try:
        await _async_install(repository, version)
    except GitHubAnonymousRateLimitError, RepositoryBusyError:
        raise
    except MarketplaceError as exception:
        # The backup that could not be removed is put back at the next start,
        # over what another install would write
        if version is None or exception.translation_key == "backup_cleanup_failed":
            raise
        repository.logger.info(
            "%s Could not install %s again, installing the newest version: %s",
            repository.string,
            version,
            exception,
        )
        await _async_install(repository, None)


async def _async_install(
    repository: IntegrationRepository, version: str | None
) -> None:
    """Install, a step that fails after the files are written is not a failure.

    The files and what the Marketplace knows of them are in place by then,
    the repository is the one to keep and a restart loads its files.
    """
    try:
        await repository.async_install_repository(ref=version)
    except MarketplaceError as exception:
        if exception.translation_key != "post_install_failed":
            raise
        repository.logger.warning(
            "%s is installed, but a step after writing its files failed: %s",
            repository.string,
            exception,
        )
        # The step that failed can be the one that asks for the restart
        repository.pending_restart = True
        repository.async_create_restart_issue()
