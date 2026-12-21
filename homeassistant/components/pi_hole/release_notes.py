"""On-demand GitHub release notes for Pi-hole update entities.

There is no shared Home Assistant helper for fetching GitHub release bodies for
local_polling integrations. Hassio/ESPHome obtain notes from local supervisors
or device state. This module keeps a bounded, integration-local cache (at most
one entry and one lock per repository) so the coordinator poll path never
depends on GitHub availability.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import logging
import time
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

# Successful bodies stay warm; failures expire sooner so transient outages recover.
SUCCESS_TTL_SECONDS = 6 * 60 * 60
FAILURE_TTL_SECONDS = 5 * 60
NOT_FOUND_TTL_SECONDS = 60 * 60
REQUEST_TIMEOUT_SECONDS = 10

GITHUB_API_VERSION = "2022-11-28"


@dataclass(slots=True, frozen=True)
class _CacheEntry:
    """Single cached release body (or miss) for one repository."""

    tag: str
    body: str | None
    expires_monotonic: float


class GitHubReleaseNotesCache:
    """Fetch and cache GitHub release Markdown bodies.

    Storage is keyed by repository only: at most one cached tag/body and one
    lock per repo, so successive version bumps replace the previous entry
    instead of accumulating indefinitely.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the cache bound to a Home Assistant instance."""
        self._hass = hass
        self._cache: dict[str, _CacheEntry] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()

    async def async_get(self, repo: str, tag: str) -> str | None:
        """Return release body for repo/tag, or None if unavailable."""
        now = time.monotonic()
        if (
            (entry := self._cache.get(repo)) is not None
            and entry.tag == tag
            and entry.expires_monotonic > now
        ):
            return entry.body

        lock = await self._async_lock_for(repo)
        async with lock:
            now = time.monotonic()
            if (
                (entry := self._cache.get(repo)) is not None
                and entry.tag == tag
                and entry.expires_monotonic > now
            ):
                return entry.body

            body, ttl = await self._async_fetch(repo, tag)
            # Always replace the single slot for this repo (tag change or refresh).
            self._cache[repo] = _CacheEntry(
                tag=tag,
                body=body,
                expires_monotonic=time.monotonic() + ttl,
            )
            return body

    async def _async_lock_for(self, repo: str) -> asyncio.Lock:
        """Return the lock for a repository, creating it if needed."""
        async with self._locks_guard:
            if repo not in self._locks:
                self._locks[repo] = asyncio.Lock()
            return self._locks[repo]

    async def _async_fetch(self, repo: str, tag: str) -> tuple[str | None, float]:
        """Fetch one release; always closes the HTTP response."""
        session = async_get_clientsession(self._hass)
        url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
        headers: Mapping[str, str] = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        }

        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                async with session.get(url, headers=headers) as response:
                    status = response.status
                    if status == 404:
                        _LOGGER.debug(
                            "GitHub release not found for %s tag %s", repo, tag
                        )
                        # Consume body so the connection can be reused cleanly.
                        await response.read()
                        return None, NOT_FOUND_TTL_SECONDS
                    if status != 200:
                        _LOGGER.debug(
                            "GitHub release fetch for %s tag %s failed: HTTP %s",
                            repo,
                            tag,
                            status,
                        )
                        await response.read()
                        return None, FAILURE_TTL_SECONDS
                    try:
                        payload: Any = await response.json(content_type=None)
                    except (aiohttp.ContentTypeError, ValueError) as err:
                        _LOGGER.debug(
                            "Invalid GitHub release JSON for %s tag %s: %s",
                            repo,
                            tag,
                            err,
                        )
                        return None, FAILURE_TTL_SECONDS
        except (TimeoutError, aiohttp.ClientError) as err:
            _LOGGER.debug(
                "GitHub release fetch error for %s tag %s: %s", repo, tag, err
            )
            return None, FAILURE_TTL_SECONDS

        if not isinstance(payload, dict):
            return None, FAILURE_TTL_SECONDS

        body = payload.get("body")
        if isinstance(body, str) and body.strip():
            return body, SUCCESS_TTL_SECONDS
        return None, SUCCESS_TTL_SECONDS
