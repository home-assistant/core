"""The tests for http static files."""

from http import HTTPStatus
from pathlib import Path

from aiohttp.test_utils import TestClient
import pytest
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.http import DOMAIN, StaticPathConfig
from homeassistant.components.http.static import CachingStaticResource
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


async def test_caching_static_resource_does_not_cache_missing_file(
    hass: HomeAssistant, mock_http_client: TestClient, tmp_path: Path
) -> None:
    """Test missing static files are not cached by browsers."""
    app = hass.http.app
    (tmp_path / "exists.js").write_text("export {};", encoding="utf-8")

    resource = CachingStaticResource("/static-test", tmp_path)
    app.router.register_resource(resource)
    app[KEY_ALLOW_CONFIGURED_CORS](resource)

    resp = await mock_http_client.get("/static-test/exists.js")
    assert resp.status == HTTPStatus.OK
    assert resp.headers["Cache-Control"] == "public, max-age=2678400"

    resp = await mock_http_client.get("/static-test/missing.js")
    assert resp.status == HTTPStatus.NOT_FOUND
    assert resp.headers["Cache-Control"] == "no-store"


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


async def test_caching_static_resource_does_not_cache_disappearing_file(
    hass: HomeAssistant, mock_http_client: TestClient, tmp_path: Path
) -> None:
    """Test a file removed after caching is not cached by browsers."""
    app = hass.http.app
    file_path = tmp_path / "exists.js"
    file_path.write_text("export {};", encoding="utf-8")

    resource = CachingStaticResource("/static-test", tmp_path)
    app.router.register_resource(resource)
    app[KEY_ALLOW_CONFIGURED_CORS](resource)

    resp = await mock_http_client.get("/static-test/exists.js")
    assert resp.status == HTTPStatus.OK
    assert resp.headers["Cache-Control"] == "public, max-age=2678400"

    file_path.unlink()

    resp = await mock_http_client.get("/static-test/exists.js")
    assert resp.status == HTTPStatus.NOT_FOUND
    assert resp.headers["Cache-Control"] == "no-store"


async def test_single_static_file_does_not_cache_missing_file(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, tmp_path: Path
) -> None:
    """Test single-file static routes do not cache missing files."""
    existing_path = tmp_path / "exists.html"
    existing_path.write_text("<html></html>", encoding="utf-8")
    missing_path = tmp_path / "missing.html"

    await hass.http.async_register_static_paths(
        [
            StaticPathConfig("/exists.html", str(existing_path)),
            StaticPathConfig("/missing.html", str(missing_path)),
        ]
    )

    client = await hass_client()
    resp = await client.get("/exists.html")
    assert resp.status == HTTPStatus.OK
    assert resp.headers["Cache-Control"] == "public, max-age=2678400"

    resp = await client.get("/missing.html")
    assert resp.status == HTTPStatus.NOT_FOUND
    assert resp.headers["Cache-Control"] == "no-store"
