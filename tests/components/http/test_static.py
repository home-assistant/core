"""The tests for http static files."""

import asyncio
import gzip
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

from aiohttp.hdrs import CACHE_CONTROL
from aiohttp.test_utils import TestClient
import pytest
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.http import DOMAIN, StaticPathConfig
from homeassistant.components.http.static import CACHE_HEADER, CachingStaticResource
from homeassistant.const import EVENT_HOMEASSISTANT_START
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import KEY_ALLOW_CONFIGURED_CORS
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
async def http(hass: HomeAssistant) -> None:
    """Ensure http is set up."""
    assert await async_setup_component(hass, DOMAIN, {})
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()


@pytest.fixture
async def mock_http_client(hass: HomeAssistant, aiohttp_client: ClientSessionGenerator):
    """Start the Home Assistant HTTP component."""
    return await aiohttp_client(hass.http.app, server_kwargs={"skip_url_asserts": True})


async def test_static_resource_show_index(
    hass: HomeAssistant, mock_http_client: TestClient, tmp_path: Path
) -> None:
    """Test static resource will return a directory index."""
    app = hass.http.app

    resource = CachingStaticResource("/", tmp_path, show_index=True)
    app.router.register_resource(resource)
    app[KEY_ALLOW_CONFIGURED_CORS](resource)

    resp = await mock_http_client.get("/")
    assert resp.status == 200
    assert resp.content_type == "text/html"


async def test_async_register_static_paths(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test registering multiple static paths."""
    assert await async_setup_component(hass, "frontend", {})
    path = str(Path(__file__).parent)
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig("/something", path),
            StaticPathConfig("/something_else", path),
        ]
    )

    client = await hass_client()
    resp = await client.get("/something/__init__.py")
    assert resp.status == HTTPStatus.OK
    resp = await client.get("/something_else/__init__.py")
    assert resp.status == HTTPStatus.OK


@pytest.fixture
def static_dir(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Register a caching static resource rooted at tmp_path."""
    resource = CachingStaticResource("/static", tmp_path)
    hass.http.app.router.register_resource(resource)
    hass.http.app[KEY_ALLOW_CONFIGURED_CORS](resource)
    return tmp_path


async def test_caching_static_resource_no_cache_header_on_404(
    mock_http_client: TestClient, static_dir: Path
) -> None:
    """Test the caching static resource sends no cache header on a 404."""
    (static_dir / "exists.js").write_text("console.log('hi');", encoding="utf-8")

    resp = await mock_http_client.get("/static/exists.js")
    assert resp.status == HTTPStatus.OK
    assert resp.headers[CACHE_CONTROL] == CACHE_HEADER

    # A missing file answers 404 without a cache header so clients don't
    # cache the 404; the miss is not learned by the response cache either.
    resp = await mock_http_client.get("/static/does-not-exist.js")
    assert resp.status == HTTPStatus.NOT_FOUND
    assert CACHE_CONTROL not in resp.headers

    resp = await mock_http_client.get("/static/does-not-exist.js")
    assert resp.status == HTTPStatus.NOT_FOUND
    assert CACHE_CONTROL not in resp.headers

    # A file created at the same path after the 404 is served normally,
    # proving the miss was not retained in the response cache.
    (static_dir / "does-not-exist.js").write_text(
        "console.log('late');", encoding="utf-8"
    )
    resp = await mock_http_client.get("/static/does-not-exist.js")
    assert resp.status == HTTPStatus.OK
    assert resp.headers[CACHE_CONTROL] == CACHE_HEADER


async def test_caching_static_resource_deleted_cached_file(
    mock_http_client: TestClient, static_dir: Path
) -> None:
    """Test a deleted cached file answers 404 without a cache header.

    The cache-hit path does no existence check of its own, so this relies on
    FileResponse.prepare() answering 404 and the header staying off it, even
    under concurrent requests. The stale cache entry is harmless: once the
    file is back it is served again.
    """
    (static_dir / "race.js").write_text("console.log('race');", encoding="utf-8")

    resp = await mock_http_client.get("/static/race.js")
    assert resp.status == HTTPStatus.OK
    assert resp.headers[CACHE_CONTROL] == CACHE_HEADER

    (static_dir / "race.js").unlink()
    resps = await asyncio.gather(
        *(mock_http_client.get("/static/race.js") for _ in range(10))
    )
    assert len(resps) == 10
    for resp in resps:
        assert resp.status == HTTPStatus.NOT_FOUND
        assert CACHE_CONTROL not in resp.headers

    (static_dir / "race.js").write_text("console.log('back');", encoding="utf-8")
    resp = await mock_http_client.get("/static/race.js")
    assert resp.status == HTTPStatus.OK
    assert resp.headers[CACHE_CONTROL] == CACHE_HEADER


async def test_caching_static_resource_no_cache_header_when_deleted_after_check(
    mock_http_client: TestClient, static_dir: Path
) -> None:
    """Test no cache header when the file vanishes after the existence check.

    Simulates the file being deleted between the miss-path is_file() check
    and FileResponse.prepare() by forcing the check to pass while the file
    does not exist. prepare() still answers 404, and the 404 must not carry
    the cache header.
    """
    with patch.object(Path, "is_file", return_value=True):
        resp = await mock_http_client.get("/static/ghost.js")
    assert resp.status == HTTPStatus.NOT_FOUND
    assert CACHE_CONTROL not in resp.headers


async def test_caching_static_resource_compressed_only_asset(
    mock_http_client: TestClient, static_dir: Path
) -> None:
    """Test a compressed-only asset still gets the cache header.

    Only asset.js.gz exists, so the plain file check misses, but aiohttp
    serves the precompressed variant to a client that accepts gzip. That
    successful response must carry the cache header.
    """
    (static_dir / "asset.js.gz").write_bytes(
        gzip.compress(b"console.log('compressed');")
    )

    resp = await mock_http_client.get(
        "/static/asset.js", headers={"Accept-Encoding": "gzip"}
    )
    assert resp.status == HTTPStatus.OK
    assert resp.headers[CACHE_CONTROL] == CACHE_HEADER
    assert "compressed" in await resp.text()
