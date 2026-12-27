"""Repositories on Forgejo and Gitea forges, such as Codeberg.

Forgejo and Gitea serve a REST API in the shape of the GitHub one below
/api/v1, and the same paths for archives and release assets. A repository on
one of them is known by its host in front of its name: codeberg.org/owner/repo.
A repository on GitHub keeps its plain owner/repo name.
"""

import re
from typing import Any, NamedTuple

from aiohttp import ClientError, ClientResponse, ClientSession
from yarl import URL

FORGE_API_PATH = "/api/v1"

# How often a forge may send a request on, within its own site
FORGE_MAX_REDIRECTS = 3

REDIRECT_STATUSES = (301, 302, 303, 307, 308)

# owner/repo as a forge answers it: two parts, neither "." nor "..";
# matched whole (fullmatch), so a trailing newline is refused too
VALID_FORGE_NAME = re.compile(r"(?!\.\.?/)[\w.-]+/(?!\.\.?\Z)[\w.-]+")


class ForgeName(NamedTuple):
    """Where a repository lives, by its full name."""

    # None for GitHub
    host: str | None

    # The owner/repo part, how the API of its host names it
    name: str


class ForgeSession:
    """The session of the API client of a forge, which stays on that forge.

    The API client follows redirects anywhere. What a forge answers becomes
    files and names here, so like a download it only comes from that forge.
    """

    def __init__(self, session: ClientSession) -> None:
        """Initialize the session."""
        self._session = session

    async def request(
        self, *, method: str, url: str, params: Any = None, **kwargs: Any
    ) -> ClientResponse:
        """Request a URL, following redirects on its own site only."""
        target = URL(url)
        origin = target.origin()
        for _ in range(FORGE_MAX_REDIRECTS + 1):
            response = await self._session.request(
                method, target, params=params, allow_redirects=False, **kwargs
            )
            if response.status not in REDIRECT_STATUSES:
                return response
            response.release()
            target = target.join(URL(response.headers.get("Location", "")))
            # The query is part of where it was sent on to
            params = None
            if target.origin() != origin:
                raise ClientError(f"{origin} redirected to {target.origin()}")
        raise ClientError(f"{origin} redirected too often")


def split_full_name(full_name: str) -> ForgeName:
    """Return the host and the owner/repo part of a full name."""
    host, separator, name = full_name.partition("/")
    if separator and "/" in name:
        return ForgeName(host, name)
    return ForgeName(None, full_name)


def forge_api_base(host: str) -> str:
    """Return the base URL of the API of a forge."""
    return f"https://{host}{FORGE_API_PATH}"


def forge_web_base(host: str) -> str:
    """Return the base URL of the web pages, archives and assets of a forge."""
    return f"https://{host}"


def valid_forge_name(name: object) -> bool:
    """Return if a name a forge answers is a safe owner/repo."""
    return isinstance(name, str) and VALID_FORGE_NAME.fullmatch(name) is not None


def forge_repository_id(host: str, repository_id: int | str) -> str:
    """Return the id the Marketplace knows a forge repository by.

    The id a forge gives is only unique on that forge, it could be the id of
    a GitHub repository as well.
    """
    return f"{host}:{repository_id}"
