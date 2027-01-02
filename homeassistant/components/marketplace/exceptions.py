"""Custom exceptions for the Marketplace."""

from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN


class MarketplaceError(HomeAssistantError):
    """The base of every error the Marketplace raises.

    With a translation key its message comes from the strings of the
    Marketplace, in English in the log and translated where the user sees it.
    """


class RepositoryArchivedError(MarketplaceError):
    """For repositories that are archived."""


class GitHubRateLimitError(MarketplaceError):
    """For GitHub API calls refused because the rate limit ran out."""

    rate_limit_translation_key = "rate_limited"

    def __init__(self, translation_placeholders: dict[str, str] | None = None) -> None:
        """Initialize the exception, what GitHub answered is the one it came from."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key=self.rate_limit_translation_key,
            translation_placeholders=translation_placeholders,
        )


class GitHubAnonymousRateLimitError(GitHubRateLimitError):
    """For a rate limit hit without a GitHub connection.

    It fails the action that hit it, the Marketplace itself carries on.
    """

    rate_limit_translation_key = "github_rate_limited"


class ForgeRateLimitError(GitHubRateLimitError):
    """For a rate limit of another forge than GitHub, which it names.

    Handled like the one of GitHub: what was known is kept.
    """

    rate_limit_translation_key = "forge_rate_limited"

    def __init__(self, host: str) -> None:
        """Initialize the exception."""
        super().__init__({"host": host})


class CatalogContentUnresolvedError(MarketplaceError):
    """For a catalog install the repository archive can not resolve.

    Nothing is written yet when it is raised, the install goes through the
    GitHub API instead.
    """


class DownloadTooLargeError(MarketplaceError):
    """For a response that is larger than the limit for it."""

    def __init__(self, url: str, limit: int) -> None:
        """Initialize the exception."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="download_too_large",
            translation_placeholders={"url": url, "limit": str(limit)},
        )
        self.limit = limit


class DownloadFailedError(MarketplaceError):
    """For a file that could not be downloaded.

    The status is what the endpoint answered, None when it did not answer. The
    size limit is the one the file is larger than, None when it is not.
    """

    def __init__(
        self,
        url: str,
        *,
        status: int | None = None,
        timed_out: bool = False,
        size_limit: int | None = None,
    ) -> None:
        """Initialize the exception."""
        super().__init__(f"Could not download {url}")
        self.url = url
        self.status = status
        self.timed_out = timed_out
        self.size_limit = size_limit


class RepositoryManifestUnreadableError(MarketplaceError):
    """For a hacs.json that could not be downloaded or is not a JSON object.

    Not for a version without one, that hacs.json is known to be missing.
    """

    def __init__(
        self,
        repository: str,
        version: str | None,
        failure: DownloadFailedError | None = None,
    ) -> None:
        """Initialize the exception, without a failure the content is not valid."""
        placeholders = {"repository": repository, "version": str(version)}
        if failure is None:
            translation_key = "version_repository_manifest_invalid"
        elif failure.status is not None:
            translation_key = "version_repository_manifest_status"
            placeholders |= {"url": failure.url, "status": str(failure.status)}
        elif failure.timed_out:
            translation_key = "version_repository_manifest_timeout"
            placeholders["url"] = failure.url
        elif failure.size_limit is not None:
            translation_key = "version_repository_manifest_too_large"
            placeholders |= {"url": failure.url, "limit": str(failure.size_limit)}
        else:
            translation_key = "version_repository_manifest_unreachable"
            placeholders["url"] = failure.url

        super().__init__(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders=placeholders,
        )


class ReplacesBuiltInNotConfirmedError(MarketplaceError):
    """For a first install over a built-in integration that was not confirmed."""

    def __init__(self, repository: str, domain: str) -> None:
        """Initialize the exception."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="replaces_built_in_not_confirmed",
            translation_placeholders={"repository": repository, "domain": domain},
        )
        self.domain = domain


class RepositoryBusyError(MarketplaceError):
    """For a repository that is being installed, it can not change meanwhile."""

    def __init__(self, repository: str) -> None:
        """Initialize the exception."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="repository_busy",
            translation_placeholders={"repository": repository},
        )


class NotModifiedError(MarketplaceError):
    """For responses that are not modified."""


class ExpectedError(MarketplaceError):
    """For a repository the Marketplace skips on purpose."""


class RepositoryExistsError(MarketplaceError):
    """For repositories that already exist."""


class ExecutionInProgressError(MarketplaceError):
    """For a queue that is already running."""


class AppRepositoryError(MarketplaceError):
    """For a repository of apps, the Marketplace does not manage those."""

    def __init__(self, repository: str) -> None:
        """Initialize the exception."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="app_repository",
            translation_placeholders={"repository": repository},
        )


class CoreRepositoryError(MarketplaceError):
    """For the repository of Home Assistant itself."""

    def __init__(self) -> None:
        """Initialize the exception."""
        super().__init__(translation_domain=DOMAIN, translation_key="core_repository")
