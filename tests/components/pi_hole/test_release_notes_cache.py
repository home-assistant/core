"""Unit tests for GitHubReleaseNotesCache."""

import asyncio
from http import HTTPStatus
from typing import Self
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from homeassistant.components.pi_hole.release_notes import (
    FAILURE_TTL_SECONDS,
    NOT_FOUND_TTL_SECONDS,
    SUCCESS_TTL_SECONDS,
    GitHubReleaseNotesCache,
    _CacheEntry,
)


class _FakeResponse:
    """Minimal async context-manager response."""

    def __init__(
        self,
        *,
        status: int = 200,
        payload: object | None = None,
        json_error: bool = False,
        hang: float | None = None,
    ) -> None:
        self.status = status
        self._payload = payload
        self._json_error = json_error
        self._hang = hang
        self.closed = False
        self.read = AsyncMock(return_value=b"")

    async def __aenter__(self) -> Self:
        if self._hang is not None:
            await asyncio.sleep(self._hang)
        return self

    async def __aexit__(self, *args: object) -> None:
        self.closed = True

    async def json(self, content_type: str | None = None) -> object:
        if self._json_error:
            raise aiohttp.ContentTypeError(MagicMock(), (), message="bad")
        return self._payload


def _patch_session(session: MagicMock):
    return patch(
        "homeassistant.components.pi_hole.release_notes.async_get_clientsession",
        return_value=session,
    )


@pytest.mark.asyncio
async def test_fetch_success_caches_and_closes() -> None:
    """Successful body is cached per repo and the response is closed."""
    response = _FakeResponse(
        status=200, payload={"tag_name": "v6.7", "body": "## Notes\n\n- a"}
    )
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    cache = GitHubReleaseNotesCache(MagicMock())

    with _patch_session(session):
        body = await cache.async_get("pi-hole/pi-hole", "v6.7")
        body_again = await cache.async_get("pi-hole/pi-hole", "v6.7")

    assert body == "## Notes\n\n- a"
    assert body_again == body
    assert session.get.call_count == 1
    assert response.closed is True
    assert set(cache._cache) == {"pi-hole/pi-hole"}
    assert cache._cache["pi-hole/pi-hole"].tag == "v6.7"


@pytest.mark.asyncio
async def test_cache_and_lock_one_entry_per_repo_on_tag_change() -> None:
    """A new tag for the same repo replaces the previous cache entry."""
    session = MagicMock()
    first = _FakeResponse(status=200, payload={"body": "notes-v1"})
    second = _FakeResponse(status=200, payload={"body": "notes-v2"})
    session.get = MagicMock(side_effect=[first, second])
    cache = GitHubReleaseNotesCache(MagicMock())

    with _patch_session(session):
        assert await cache.async_get("pi-hole/pi-hole", "v1") == "notes-v1"
        assert await cache.async_get("pi-hole/pi-hole", "v2") == "notes-v2"

    assert session.get.call_count == 2
    assert set(cache._cache) == {"pi-hole/pi-hole"}
    assert set(cache._locks) == {"pi-hole/pi-hole"}
    assert cache._cache["pi-hole/pi-hole"].tag == "v2"
    assert cache._cache["pi-hole/pi-hole"].body == "notes-v2"
    assert first.closed is True
    assert second.closed is True


@pytest.mark.asyncio
async def test_fetch_not_found_uses_not_found_ttl() -> None:
    """404 is cached with the not-found TTL and response is drained/closed."""
    response = _FakeResponse(status=HTTPStatus.NOT_FOUND)
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    cache = GitHubReleaseNotesCache(MagicMock())

    with _patch_session(session):
        body = await cache.async_get("pi-hole/web", "v0.0")

    assert body is None
    assert response.closed is True
    assert response.read.await_count == 1
    remaining = (
        cache._cache["pi-hole/web"].expires_monotonic
        - asyncio.get_running_loop().time()
    )
    assert remaining <= NOT_FOUND_TTL_SECONDS + 1
    assert remaining > FAILURE_TTL_SECONDS


@pytest.mark.asyncio
async def test_fetch_connection_error_short_ttl_then_recover() -> None:
    """Network failures use short TTL; after expiry a retry can succeed."""
    session = MagicMock()
    cache = GitHubReleaseNotesCache(MagicMock())
    session.get = MagicMock(side_effect=aiohttp.ClientConnectionError("down"))

    with _patch_session(session):
        assert await cache.async_get("pi-hole/FTL", "v6.9.1") is None

    remaining = (
        cache._cache["pi-hole/FTL"].expires_monotonic
        - asyncio.get_running_loop().time()
    )
    assert remaining <= FAILURE_TTL_SECONDS + 1

    cache._cache["pi-hole/FTL"] = _CacheEntry(
        tag="v6.9.1", body=None, expires_monotonic=0.0
    )
    ok = _FakeResponse(status=200, payload={"body": "FTL fixed"})
    session.get = MagicMock(return_value=ok)
    with _patch_session(session):
        assert await cache.async_get("pi-hole/FTL", "v6.9.1") == "FTL fixed"
    assert ok.closed is True


@pytest.mark.asyncio
async def test_empty_body_is_success_cache() -> None:
    """Empty release body is a resolved miss with success TTL."""
    response = _FakeResponse(status=200, payload={"tag_name": "v1", "body": "  "})
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    cache = GitHubReleaseNotesCache(MagicMock())
    with _patch_session(session):
        assert await cache.async_get("pi-hole/pi-hole", "v1") is None
    remaining = (
        cache._cache["pi-hole/pi-hole"].expires_monotonic
        - asyncio.get_running_loop().time()
    )
    assert remaining > FAILURE_TTL_SECONDS
    assert remaining <= SUCCESS_TTL_SECONDS + 1


@pytest.mark.asyncio
async def test_http_error_drains_and_closes() -> None:
    """Non-404 HTTP errors drain the body and close the response."""
    response = _FakeResponse(status=HTTPStatus.BAD_GATEWAY)
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    cache = GitHubReleaseNotesCache(MagicMock())
    with _patch_session(session):
        assert await cache.async_get("pi-hole/pi-hole", "v6.7") is None
    assert response.read.await_count == 1
    assert response.closed is True


@pytest.mark.asyncio
async def test_invalid_json_returns_none() -> None:
    """Invalid JSON payloads are treated as soft failures."""
    response = _FakeResponse(status=200, json_error=True)
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    cache = GitHubReleaseNotesCache(MagicMock())
    with _patch_session(session):
        assert await cache.async_get("pi-hole/web", "v6.6.2") is None
    assert response.closed is True


@pytest.mark.asyncio
async def test_non_dict_payload_returns_none() -> None:
    """Non-object JSON is a soft failure."""
    response = _FakeResponse(status=200, payload=["not", "a", "dict"])
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    cache = GitHubReleaseNotesCache(MagicMock())
    with _patch_session(session):
        assert await cache.async_get("pi-hole/pi-hole", "v6.7") is None


@pytest.mark.asyncio
async def test_timeout_returns_none() -> None:
    """Request timeouts do not raise out of async_get."""
    response = _FakeResponse(status=200, hang=30.0)
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    cache = GitHubReleaseNotesCache(MagicMock())
    with (
        _patch_session(session),
        patch(
            "homeassistant.components.pi_hole.release_notes.REQUEST_TIMEOUT_SECONDS",
            0.01,
        ),
    ):
        assert await cache.async_get("pi-hole/FTL", "v6.9.1") is None


@pytest.mark.asyncio
async def test_concurrent_gets_single_fetch() -> None:
    """Concurrent callers for the same repo share one in-flight fetch."""
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowResponse(_FakeResponse):
        async def __aenter__(self) -> Self:
            started.set()
            await release.wait()
            return self

    response = _SlowResponse(status=200, payload={"body": "shared"})
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    cache = GitHubReleaseNotesCache(MagicMock())

    with _patch_session(session):
        task1 = asyncio.create_task(cache.async_get("pi-hole/pi-hole", "v6.7"))
        await started.wait()
        task2 = asyncio.create_task(cache.async_get("pi-hole/pi-hole", "v6.7"))
        # Give task2 time to block on the repo lock
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(task1, task2)

    assert results == ["shared", "shared"]
    assert session.get.call_count == 1
    assert response.closed is True
    assert set(cache._cache) == {"pi-hole/pi-hole"}
