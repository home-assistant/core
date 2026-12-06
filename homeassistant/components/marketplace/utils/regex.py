"""Regex utils."""

import re

RE_REPOSITORY = re.compile(
    r"(?:(?:.*github.com.)|^)([A-Za-z0-9-]+\/[\w.-]+?)(?:(?:\.git)?|(?:[^\w.-].*)?)$"
)

# A repository on a Forgejo or Gitea host, by its web address: host/owner/repo
RE_FORGE_REPOSITORY = re.compile(
    r"^https://"
    # a host name (one label or more, as on a home network) or an IPv4 address
    r"([a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*(?::\d{1,5})?)"
    # owner and repository, never "." or "..": they would change the API path
    r"/((?!\.\.?/)[\w.-]+/(?!\.\.?(?:\.git)?/?$)[\w.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


def extract_repository_from_url(url: str) -> str | None:
    """Extract the owner/repo part form a URL.

    A repository on another forge than GitHub keeps its host in front.
    """
    if (forge := re.match(RE_FORGE_REPOSITORY, url.strip())) and (
        host := forge.group(1).lower()
    ) not in ("github.com", "www.github.com"):
        return f"{host}/{forge.group(2).lower()}"

    match = re.match(RE_REPOSITORY, url)
    if not match:
        return None
    return match.group(1).lower()
