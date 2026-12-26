"""On-demand GitHub release notes cache for Pi-hole update entities."""

import asyncio
from dataclasses import dataclass
import logging
import time
from typing import Any

from aiogithubapi import (
    GitHubAPI,
    GitHubException,
    GitHubNotFoundException,
    HttpStatusCode,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

SUCCESS_TTL_SECONDS = 6 * 60 * 60
FAILURE_TTL_SECONDS = 5 * 60
NOT_FOUND_TTL_SECONDS = 60 * 60
REQUEST_TIMEOUT_SECONDS = 10


@dataclass(slots=True, frozen=True)
class _CacheEntry:
    """Cached release body for one repository."""

    tag: str
    body: str | None
    expires_monotonic: float


class GitHubReleaseNotesCache:
    """Fetch and cache GitHub release bodies, one entry per repository."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the cache."""
        # Empty token: anonymous public API; do not pick up GITHUB_TOKEN from the env.
        self._client = GitHubAPI(token="", session=async_get_clientsession(hass))
        self._cache: dict[str, _CacheEntry] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def async_get(self, repo: str, tag: str) -> str | None:
        """Return release body for repo/tag, or None if unavailable."""
        now = time.monotonic()
        if (
            (entry := self._cache.get(repo)) is not None
            and entry.tag == tag
            and entry.expires_monotonic > now
        ):
            return entry.body

        lock = self._locks.setdefault(repo, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            if (
                (entry := self._cache.get(repo)) is not None
                and entry.tag == tag
                and entry.expires_monotonic > now
            ):
                return entry.body

            body, ttl = await self._async_fetch(repo, tag)
            self._cache[repo] = _CacheEntry(
                tag=tag,
                body=body,
                expires_monotonic=time.monotonic() + ttl,
            )
            return body

    async def _async_fetch(self, repo: str, tag: str) -> tuple[str | None, float]:
        """Fetch one release via aiogithubapi."""
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                response = await self._client.generic(
                    endpoint=f"/repos/{repo}/releases/tags/{tag}"
                )
        except GitHubNotFoundException:
            _LOGGER.debug("GitHub release not found for %s tag %s", repo, tag)
            return None, NOT_FOUND_TTL_SECONDS
        except (TimeoutError, GitHubException) as err:
            _LOGGER.debug(
                "GitHub release fetch error for %s tag %s: %s", repo, tag, err
            )
            return None, FAILURE_TTL_SECONDS

        # aiogithubapi does not map every non-2xx status to an exception (e.g. 502).
        status = int(response.status) if response.status is not None else 0
        if status == HttpStatusCode.NOT_FOUND:
            _LOGGER.debug("GitHub release not found for %s tag %s", repo, tag)
            return None, NOT_FOUND_TTL_SECONDS
        if status != HttpStatusCode.OK:
            _LOGGER.debug(
                "GitHub release fetch for %s tag %s failed: HTTP %s",
                repo,
                tag,
                status,
            )
            return None, FAILURE_TTL_SECONDS

        payload: Any = response.data
        if not isinstance(payload, dict):
            _LOGGER.debug(
                "Invalid GitHub release payload for %s tag %s: %s",
                repo,
                tag,
                type(payload).__name__,
            )
            return None, FAILURE_TTL_SECONDS

        if "body" not in payload:
            _LOGGER.debug(
                "GitHub release payload for %s tag %s missing body field", repo, tag
            )
            return None, FAILURE_TTL_SECONDS

        body = payload["body"]
        if body is not None and not isinstance(body, str):
            _LOGGER.debug(
                "GitHub release body for %s tag %s has invalid type %s",
                repo,
                tag,
                type(body).__name__,
            )
            return None, FAILURE_TTL_SECONDS

        if isinstance(body, str) and body.strip():
            return body, SUCCESS_TTL_SECONDS
        # Empty/null body is a resolved miss with the success TTL.
        return None, SUCCESS_TTL_SECONDS
