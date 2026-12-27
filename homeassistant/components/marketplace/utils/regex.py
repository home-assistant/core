"""Regex utils."""

import re

HTTPS_PORT = 443
MAX_PORT = 65535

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
    if forge := re.match(RE_FORGE_REPOSITORY, url.strip()):
        host, _, port = forge.group(1).lower().partition(":")
        name = forge.group(2).lower()
        if port and int(port) > MAX_PORT:
            return None
        # The default port is left out: with and without it is the same place
        if port and int(port) != HTTPS_PORT:
            return f"{host}:{int(port)}/{name}"
        if host in ("github.com", "www.github.com"):
            return name
        return f"{host}/{name}"

    match = re.match(RE_REPOSITORY, url)
    if not match:
        return None
    return match.group(1).lower()
