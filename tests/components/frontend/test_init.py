"""The tests for Home Assistant frontend."""

from collections.abc import Generator
from contextlib import nullcontext
from http import HTTPStatus
from pathlib import Path
import re
from typing import Any
from unittest.mock import patch

from aiohttp.test_utils import TestClient
from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import (
    ClientSessionGenerator,
    MockHAClientWebSocket,
    WebSocketGenerator,
)

from homeassistant.components.frontend import (
    CONF_DEVELOPMENT_PR,
    CONF_EXTRA_JS_URL_ES5,
    CONF_EXTRA_MODULE_URL,
    CONF_GITHUB_TOKEN,
    CONF_THEMES,
    CONFIG_SCHEMA,
    DATA_PANELS,
    DOMAIN,
    EVENT_PANELS_UPDATED,
    THEMES_STORAGE_KEY,
    add_extra_js_url,
    async_get_theme_names,
    async_panel_exists,
    async_register_built_in_panel,
    async_remove_panel,
    remove_extra_js_url,
)
from homeassistant.components.frontend.helpers import DEFAULT_THEME_COLOR
from homeassistant.components.frontend.services import (
    FrontendService,
    FrontendServiceArgument,
)
from homeassistant.components.websocket_api import TYPE_RESULT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_setup_component

MOCK_THEMES = {
    "happy": {"primary-color": "red", "app-header-background-color": "blue"},
    "dark": {"primary-color": "black"},
    "light_only": {
        "primary-color": "blue",
        "modes": {
            "light": {"secondary-color": "black"},
        },
    },
    "dark_only": {
        "primary-color": "blue",
        "modes": {
            "dark": {"secondary-color": "white"},
        },
    },
    "light_and_dark": {
        "primary-color": "blue",
        "modes": {
            "light": {"secondary-color": "black"},
            "dark": {"secondary-color": "white"},
        },
    },
}

CONFIG_THEMES = {DOMAIN: {CONF_THEMES: MOCK_THEMES}}


@pytest.fixture
async def ignore_frontend_deps(hass: HomeAssistant) -> None:
    """Frontend dependencies."""
    frontend = await async_get_integration(hass, "frontend")
    for dep in frontend.dependencies:
        if dep not in ("http", "websocket_api"):
            hass.config.components.add(dep)


@pytest.fixture
async def frontend(hass: HomeAssistant, ignore_frontend_deps: None) -> None:
    """Frontend setup with themes."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {},
    )


@pytest.fixture
async def frontend_themes(hass: HomeAssistant) -> None:
    """Frontend setup with themes."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        CONFIG_THEMES,
    )


@pytest.fixture
def aiohttp_client(
    aiohttp_client: ClientSessionGenerator,
    socket_enabled: None,
) -> ClientSessionGenerator:
    """Return aiohttp_client and allow opening sockets."""
    return aiohttp_client


@pytest.fixture
async def mock_http_client(
    hass: HomeAssistant, aiohttp_client: ClientSessionGenerator, frontend: None
) -> TestClient:
    """Start the Home Assistant HTTP component."""
    return await aiohttp_client(hass.http.app)


@pytest.fixture
async def themes_ws_client(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, frontend_themes: None
) -> MockHAClientWebSocket:
    """Start the Home Assistant HTTP component."""
    return await hass_ws_client(hass)


@pytest.fixture
async def ws_client(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, frontend: None
) -> MockHAClientWebSocket:
    """Start the Home Assistant HTTP component."""
    return await hass_ws_client(hass)


@pytest.fixture
async def mock_http_client_with_extra_js(
    hass: HomeAssistant,
    aiohttp_client: ClientSessionGenerator,
    ignore_frontend_deps: None,
) -> TestClient:
    """Start the Home Assistant HTTP component."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_EXTRA_MODULE_URL: ["/local/my_module.js"],
                CONF_EXTRA_JS_URL_ES5: ["/local/my_es5.js"],
            }
        },
    )
    return await aiohttp_client(hass.http.app)


@pytest.fixture
def mock_onboarded() -> Generator[None]:
    """Mock that we're onboarded."""
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded", return_value=True
    ):
        yield


@pytest.mark.usefixtures("mock_onboarded")
async def test_frontend_and_static(mock_http_client: TestClient) -> None:
    """Test if we can get the frontend."""
    resp = await mock_http_client.get("")
    assert resp.status == 200
    assert "cache-control" not in resp.headers

    text = await resp.text()

    # Test we can retrieve frontend.js
    frontendjs = re.search(r"(?P<app>\/frontend_es5\/app.[A-Za-z0-9_-]{16}.js)", text)

    assert frontendjs is not None, text
    resp = await mock_http_client.get(frontendjs.groups(0)[0])
    assert resp.status == 200
    assert "public" in resp.headers.get("cache-control")


@pytest.mark.parametrize("sw_url", ["/sw-modern.js", "/sw-legacy.js"])
async def test_dont_cache_service_worker(
    mock_http_client: TestClient, sw_url: str
) -> None:
    """Test that we don't cache the service worker."""
    resp = await mock_http_client.get(sw_url)
    assert resp.status == 200
    assert "cache-control" not in resp.headers


async def test_404(mock_http_client: TestClient) -> None:
    """Test for HTTP 404 error."""
    resp = await mock_http_client.get("/not-existing")
    assert resp.status == HTTPStatus.NOT_FOUND


async def test_we_cannot_POST_to_root(mock_http_client: TestClient) -> None:
    """Test that POST is not allow to root."""
    resp = await mock_http_client.post("/")
    assert resp.status == 405


async def test_themes_api(
    hass: HomeAssistant, themes_ws_client: MockHAClientWebSocket
) -> None:
    """Test that /api/themes returns correct data."""
    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "default"
    assert msg["result"]["default_dark_theme"] is None
    assert msg["result"]["themes"] == MOCK_THEMES

    # recovery mode
    hass.config.recovery_mode = True
    await themes_ws_client.send_json({"id": 6, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "default"
    assert msg["result"]["themes"] == {}

    # safe mode
    hass.config.recovery_mode = False
    hass.config.safe_mode = True
    await themes_ws_client.send_json({"id": 7, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "default"
    assert msg["result"]["themes"] == {}


@pytest.mark.usefixtures("ignore_frontend_deps")
async def test_themes_persist(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that theme settings are restores after restart."""
    hass_storage[THEMES_STORAGE_KEY] = {
        "key": THEMES_STORAGE_KEY,
        "version": 1,
        "data": {
            "frontend_default_theme": "happy",
            "frontend_default_dark_theme": "dark",
        },
    }

    assert await async_setup_component(hass, DOMAIN, CONFIG_THEMES)
    themes_ws_client = await hass_ws_client(hass)

    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "happy"
    assert msg["result"]["default_dark_theme"] == "dark"


@pytest.mark.usefixtures("frontend_themes")
async def test_themes_save_storage(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that theme settings are restores after restart."""

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "happy"},
        blocking=True,
    )

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "dark", FrontendServiceArgument.MODE: "dark"},
        blocking=True,
    )

    # To trigger the call_later
    freezer.tick(60.0)
    async_fire_time_changed(hass)
    # To execute the save
    await hass.async_block_till_done()

    assert hass_storage[THEMES_STORAGE_KEY]["data"] == {
        "frontend_default_theme": "happy",
        "frontend_default_dark_theme": "dark",
    }


@pytest.mark.usefixtures("frontend_themes")
async def test_themes_save_storage_new_schema(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that theme settings are restores after restart."""

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {
            FrontendServiceArgument.NAME: "happy",
            FrontendServiceArgument.NAME_DARK: "dark",
        },
        blocking=True,
    )

    # To trigger the call_later
    freezer.tick(60.0)
    async_fire_time_changed(hass)
    # To execute the save
    await hass.async_block_till_done()

    assert hass_storage[THEMES_STORAGE_KEY]["data"] == {
        "frontend_default_theme": "happy",
        "frontend_default_dark_theme": "dark",
    }


async def test_themes_set_theme(
    hass: HomeAssistant, themes_ws_client: MockHAClientWebSocket
) -> None:
    """Test frontend.set_theme service."""
    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "happy"},
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "happy"

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "default"},
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 6, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "default"

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "happy"},
        blocking=True,
    )

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "none"},
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 7, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "default"


async def test_themes_set_theme_wrong_name(
    hass: HomeAssistant, themes_ws_client: MockHAClientWebSocket
) -> None:
    """Test frontend.set_theme service called with wrong name."""

    with pytest.raises(
        probatio.error.MultipleInvalid,
        match="Theme wrong not found",
    ):
        await hass.services.async_call(
            DOMAIN,
            FrontendService.SET_THEME,
            {FrontendServiceArgument.NAME: "wrong"},
            blocking=True,
        )

    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})

    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "default"


async def test_themes_set_dark_theme(
    hass: HomeAssistant, themes_ws_client: MockHAClientWebSocket
) -> None:
    """Test frontend.set_theme service called with dark mode."""

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "dark", FrontendServiceArgument.MODE: "dark"},
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_dark_theme"] == "dark"

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "default", FrontendServiceArgument.MODE: "dark"},
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 6, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_dark_theme"] == "default"

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "none", FrontendServiceArgument.MODE: "dark"},
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 7, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_dark_theme"] is None

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {
            FrontendServiceArgument.NAME: "light_and_dark",
            FrontendServiceArgument.MODE: "dark",
        },
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 8, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_dark_theme"] == "light_and_dark"


async def test_themes_set_combined_theme(
    hass: HomeAssistant, themes_ws_client: MockHAClientWebSocket
) -> None:
    """Test frontend.set_theme service setting both light and dark modes."""

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME_DARK: "dark"},
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "default"
    assert msg["result"]["default_dark_theme"] == "dark"

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "happy"},
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 6, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "happy"
    assert msg["result"]["default_dark_theme"] == "dark"

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {
            FrontendServiceArgument.NAME: "light_only",
            FrontendServiceArgument.NAME_DARK: "dark_only",
        },
        blocking=True,
    )

    await themes_ws_client.send_json({"id": 7, "type": "frontend/get_themes"})
    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_theme"] == "light_only"
    assert msg["result"]["default_dark_theme"] == "dark_only"


@pytest.mark.usefixtures("frontend")
@pytest.mark.parametrize(
    ("schema"), [{"name": "wrong", "mode": "dark"}, {"name_dark": "wrong"}]
)
async def test_themes_set_dark_theme_wrong_name(
    hass: HomeAssistant, themes_ws_client: MockHAClientWebSocket, schema
) -> None:
    """Test frontend.set_theme service called with mode dark and wrong name."""
    with pytest.raises(
        probatio.error.MultipleInvalid,
        match="Theme wrong not found",
    ):
        await hass.services.async_call(
            DOMAIN, FrontendService.SET_THEME, schema, blocking=True
        )

    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})

    msg = await themes_ws_client.receive_json()

    assert msg["result"]["default_dark_theme"] is None


@pytest.mark.usefixtures("frontend")
async def test_themes_reload_themes(
    hass: HomeAssistant, themes_ws_client: MockHAClientWebSocket
) -> None:
    """Test frontend.reload_themes service."""

    with patch(
        "homeassistant.components.frontend.services.async_hass_config_yaml",
        return_value={DOMAIN: {CONF_THEMES: {"sad": {"primary-color": "blue"}}}},
    ):
        with pytest.raises(
            probatio.error.MultipleInvalid,
            match="Theme happy not found",
        ):
            await hass.services.async_call(
                DOMAIN,
                FrontendService.SET_THEME,
                {FrontendServiceArgument.NAME: "happy"},
                blocking=True,
            )
        await hass.services.async_call(
            DOMAIN, FrontendService.RELOAD_THEMES, blocking=True
        )

    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})

    msg = await themes_ws_client.receive_json()

    assert msg["result"]["themes"] == {"sad": {"primary-color": "blue"}}
    assert msg["result"]["default_theme"] == "default"


@pytest.mark.usefixtures("frontend")
@pytest.mark.parametrize(
    ("invalid_theme", "error", "log"),
    [
        (
            {
                "invalid0": "blue",
            },
            "expected a mapping",
            None,
        ),
        (
            {
                "invalid1": {
                    "primary-color": "black",
                    "modes": "light:{} dark:{}",
                }
            },
            None,
            "expected a mapping",
        ),
        (
            {
                "invalid2": None,
            },
            "expected a mapping",
            None,
        ),
        (
            {
                "invalid3": {
                    "primary-color": "black",
                    "modes": {},
                }
            },
            None,
            "at least one of ['light', 'dark'] is required",
        ),
        (
            {
                "invalid4": {
                    "primary-color": "black",
                    "modes": None,
                }
            },
            "string value is None",
            None,
        ),
        (
            {
                "invalid5": {
                    "primary-color": "black",
                    "modes": {"light": {}, "dank": {}},
                }
            },
            "not a valid option.*dank",
            None,
        ),
    ],
)
async def test_themes_reload_invalid(
    hass: HomeAssistant,
    themes_ws_client: MockHAClientWebSocket,
    invalid_theme: dict,
    error: str | None,
    log: str | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test frontend.reload_themes service with an invalid theme."""

    with patch(
        "homeassistant.components.frontend.services.async_hass_config_yaml",
        return_value={DOMAIN: {CONF_THEMES: {"happy": {"primary-color": "pink"}}}},
    ):
        await hass.services.async_call(
            DOMAIN, FrontendService.RELOAD_THEMES, blocking=True
        )

    with (
        patch(
            "homeassistant.components.frontend.services.async_hass_config_yaml",
            return_value={DOMAIN: {CONF_THEMES: invalid_theme}},
        ),
        pytest.raises(HomeAssistantError, match=rf"Failed to reload themes.*{error}")
        if error is not None
        else nullcontext(),
    ):
        await hass.services.async_call(
            DOMAIN, FrontendService.RELOAD_THEMES, blocking=True
        )

    if log is not None:
        assert log in caplog.text

    await themes_ws_client.send_json({"id": 5, "type": "frontend/get_themes"})

    msg = await themes_ws_client.receive_json()

    expected_themes = {"happy": {"primary-color": "pink"}}
    if error is None:
        expected_themes = {}

    assert msg["result"]["themes"] == expected_themes
    assert msg["result"]["default_theme"] == "default"


async def test_missing_themes(ws_client: MockHAClientWebSocket) -> None:
    """Test that themes API works when themes are not defined."""
    await ws_client.send_json({"id": 5, "type": "frontend/get_themes"})

    msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["default_theme"] == "default"
    assert msg["result"]["themes"] == {}


@pytest.mark.usefixtures("mock_onboarded")
async def test_extra_js(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_http_client_with_extra_js: TestClient,
) -> None:
    """Test that extra javascript is loaded."""

    async def get_response():
        resp = await mock_http_client_with_extra_js.get("")
        assert resp.status == 200
        assert "cache-control" not in resp.headers

        return await resp.text()

    text = await get_response()
    assert '"/local/my_module.js"' in text
    assert '"/local/my_es5.js"' in text

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "frontend/subscribe_extra_js"})
    msg = await client.receive_json()

    assert msg["success"] is True
    subscription_id = msg["id"]

    # Test dynamically adding and removing extra javascript
    add_extra_js_url(hass, "/local/my_module_2.js", False)
    add_extra_js_url(hass, "/local/my_es5_2.js", True)
    text = await get_response()
    assert '"/local/my_module_2.js"' in text
    assert '"/local/my_es5_2.js"' in text

    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    assert msg["event"] == {
        "change_type": "added",
        "item": {"type": "module", "url": "/local/my_module_2.js"},
    }
    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    assert msg["event"] == {
        "change_type": "added",
        "item": {"type": "es5", "url": "/local/my_es5_2.js"},
    }

    remove_extra_js_url(hass, "/local/my_module_2.js", False)
    remove_extra_js_url(hass, "/local/my_es5_2.js", True)
    text = await get_response()
    assert '"/local/my_module_2.js"' not in text
    assert '"/local/my_es5_2.js"' not in text

    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    assert msg["event"] == {
        "change_type": "removed",
        "item": {"type": "module", "url": "/local/my_module_2.js"},
    }
    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    assert msg["event"] == {
        "change_type": "removed",
        "item": {"type": "es5", "url": "/local/my_es5_2.js"},
    }

    # Remove again should not raise
    remove_extra_js_url(hass, "/local/my_module_2.js", False)
    remove_extra_js_url(hass, "/local/my_es5_2.js", True)
    text = await get_response()
    assert '"/local/my_module_2.js"' not in text
    assert '"/local/my_es5_2.js"' not in text

    # safe mode
    hass.config.safe_mode = True
    text = await get_response()
    assert '"/local/my_module.js"' not in text
    assert '"/local/my_es5.js"' not in text

    # Test dynamically adding extra javascript
    add_extra_js_url(hass, "/local/my_module_2.js", False)
    add_extra_js_url(hass, "/local/my_es5_2.js", True)
    text = await get_response()
    assert '"/local/my_module_2.js"' not in text
    assert '"/local/my_es5_2.js"' not in text


async def test_extra_js_integrations(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test the integration that registered an extra module is exposed."""

    def register_from(domain: str, url: str) -> None:
        namespace: dict[str, Any] = {}
        exec(  # noqa: S102
            compile(
                "def register(hass, url, add):\n    add(hass, url)\n",
                f"/config/custom_components/{domain}/__init__.py",
                "exec",
            ),
            namespace,
        )
        namespace["register"](hass, url, add_extra_js_url)

    async def get_integrations() -> dict[str, str]:
        await ws_client.send_json_auto_id(
            {"type": "frontend/get_extra_js_integrations"}
        )
        msg = await ws_client.receive_json()
        assert msg["success"]
        return msg["result"]

    register_from("my_integration", "/my_integration/card.js")
    add_extra_js_url(hass, "/local/other.js")
    assert await get_integrations() == {"/my_integration/card.js": "my_integration"}

    # Another integration registering the same URL replaces the owner
    register_from("other_integration", "/my_integration/card.js")
    assert await get_integrations() == {"/my_integration/card.js": "other_integration"}

    # Registering it again outside an integration clears the owner
    add_extra_js_url(hass, "/my_integration/card.js")
    assert await get_integrations() == {}

    register_from("my_integration", "/my_integration/card.js")
    remove_extra_js_url(hass, "/my_integration/card.js")
    assert await get_integrations() == {}


async def test_get_panels(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_http_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test get_panels command."""
    events = async_capture_events(hass, EVENT_PANELS_UPDATED)

    resp = await mock_http_client.get("/map")
    assert resp.status == HTTPStatus.NOT_FOUND

    async_register_built_in_panel(
        hass, "map", "Map", "mdi:tooltip-account", require_admin=True
    )

    resp = await mock_http_client.get("/map")
    assert resp.status == 200

    assert len(events) == 1

    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "get_panels"})

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["map"]["component_name"] == "map"
    assert msg["result"]["map"]["url_path"] == "map"
    assert msg["result"]["map"]["icon"] == "mdi:tooltip-account"
    assert msg["result"]["map"]["title"] == "Map"
    assert msg["result"]["map"]["require_admin"] is True
    assert msg["result"]["map"]["default_visible"] is True

    async_remove_panel(hass, "map")

    resp = await mock_http_client.get("/map")
    assert resp.status == HTTPStatus.NOT_FOUND

    assert len(events) == 2

    # Remove again, will warn but not trigger event
    async_remove_panel(hass, "map")
    assert "Removing unknown panel map" in caplog.text
    caplog.clear()

    # Remove again, without warning
    async_remove_panel(hass, "map", warn_if_unknown=False)
    assert "Removing unknown panel map" not in caplog.text


@pytest.mark.usefixtures("frontend")
async def test_async_panel_exists(hass: HomeAssistant) -> None:
    """Test async_panel_exists helper."""
    assert async_panel_exists(hass, "test_panel") is False

    async_register_built_in_panel(hass, "test_panel")
    assert async_panel_exists(hass, "test_panel") is True

    async_remove_panel(hass, "test_panel")
    assert async_panel_exists(hass, "test_panel") is False


@pytest.mark.usefixtures("ignore_frontend_deps")
async def test_async_get_theme_names(hass: HomeAssistant) -> None:
    """Test async_get_theme_names helper."""
    assert async_get_theme_names(hass) == []

    assert await async_setup_component(hass, DOMAIN, CONFIG_THEMES)
    assert async_get_theme_names(hass) == sorted(MOCK_THEMES)


async def test_register_panel_collision_names_the_owner(hass: HomeAssistant) -> None:
    """Test that the collision error says which component holds the URL path.

    The path is often claimed by a dashboard or a custom panel rather than by
    the integration that fails, and the failure takes that integration down,
    so the message has to point at the holder.
    """
    async_register_built_in_panel(hass, "lovelace", frontend_url_path="todo")

    with pytest.raises(ValueError, match="Overwriting panel todo owned by lovelace"):
        async_register_built_in_panel(hass, "todo", frontend_url_path="todo")

    # Registering with update=True stays allowed.
    async_register_built_in_panel(hass, "todo", frontend_url_path="todo", update=True)
    assert hass.data[DATA_PANELS]["todo"].component_name == "todo"


async def test_get_panels_non_admin(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket, hass_admin_user: MockUser
) -> None:
    """Test get_panels command."""
    hass_admin_user.groups = []

    async_register_built_in_panel(
        hass, "map", "Map", "mdi:tooltip-account", require_admin=True
    )
    async_register_built_in_panel(hass, "history", "History", "mdi:history")

    await ws_client.send_json({"id": 5, "type": "get_panels"})

    msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert "history" in msg["result"]
    assert "map" not in msg["result"]


async def test_panel_sidebar_default_visible(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_http_client: TestClient,
) -> None:
    """Test sidebar_default_visible property in panels."""
    async_register_built_in_panel(
        hass,
        "default_panel",
        "Default Panel",
    )
    async_register_built_in_panel(
        hass,
        "visible_panel",
        "Visible Panel",
        "mdi:eye",
        sidebar_default_visible=True,
    )
    async_register_built_in_panel(
        hass,
        "hidden_panel",
        "Hidden Panel",
        "mdi:eye-off",
        sidebar_default_visible=False,
    )

    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "get_panels"})

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["default_panel"]["default_visible"] is True
    assert msg["result"]["visible_panel"]["default_visible"] is True
    assert msg["result"]["hidden_panel"]["default_visible"] is False


async def test_get_translations(ws_client: MockHAClientWebSocket) -> None:
    """Test get_translations command."""
    with patch(
        "homeassistant.components.frontend.async_get_translations",
        side_effect=lambda hass, lang, category, integrations, config_flow: {
            "lang": lang
        },
    ):
        await ws_client.send_json(
            {
                "id": 5,
                "type": "frontend/get_translations",
                "language": "nl",
                "category": "lang",
            }
        )
        msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {"resources": {"lang": "nl"}}


async def test_get_translations_for_integrations(
    ws_client: MockHAClientWebSocket,
) -> None:
    """Test get_translations for integrations command."""
    with patch(
        "homeassistant.components.frontend.async_get_translations",
        side_effect=lambda hass, lang, category, integration, config_flow: {
            "lang": lang,
            "integration": integration,
        },
    ):
        await ws_client.send_json(
            {
                "id": 5,
                "type": "frontend/get_translations",
                "integration": ["frontend", "http"],
                "language": "nl",
                "category": "lang",
            }
        )
        msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert set(msg["result"]["resources"]["integration"]) == {"frontend", "http"}


async def test_get_translations_for_single_integration(
    ws_client: MockHAClientWebSocket,
) -> None:
    """Test get_translations for integration command."""
    with patch(
        "homeassistant.components.frontend.async_get_translations",
        side_effect=lambda hass, lang, category, integrations, config_flow: {
            "lang": lang,
            "integration": integrations,
        },
    ):
        await ws_client.send_json(
            {
                "id": 5,
                "type": "frontend/get_translations",
                "integration": "http",
                "language": "nl",
                "category": "lang",
            }
        )
        msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {"resources": {"lang": "nl", "integration": ["http"]}}


async def test_auth_load(hass: HomeAssistant) -> None:
    """Test auth component loaded by default."""
    frontend = await async_get_integration(hass, "frontend")
    assert "auth" in frontend.dependencies


async def test_onboarding_load(hass: HomeAssistant) -> None:
    """Test onboarding component loaded by default."""
    frontend = await async_get_integration(hass, "frontend")
    assert "onboarding" in frontend.dependencies


async def test_auth_authorize(mock_http_client: TestClient) -> None:
    """Test the authorize endpoint works."""
    resp = await mock_http_client.get(
        "/auth/authorize?response_type=code&client_id=https://localhost/&"
        "redirect_uri=https://localhost/&state=123%23456"
    )
    assert resp.status == 200
    # No caching of auth page.
    assert "cache-control" not in resp.headers

    text = await resp.text()

    # Test we can retrieve authorize.js
    authorizejs = re.search(
        r"(?P<app>\/frontend_latest\/authorize.[A-Za-z0-9_-]{16}.js)", text
    )

    assert authorizejs is not None, text
    resp = await mock_http_client.get(authorizejs.groups(0)[0])
    assert resp.status == 200
    assert "public" in resp.headers.get("cache-control")


async def test_get_version(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test get_version command."""
    frontend = await async_get_integration(hass, "frontend")
    cur_version = next(
        req.split("==", 1)[1]
        for req in frontend.requirements
        if req.startswith("home-assistant-frontend==")
    )

    await ws_client.send_json({"id": 5, "type": "frontend/get_version"})
    msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {"version": cur_version}


@pytest.mark.parametrize(
    ("from_url", "to_url", "expected_status"),
    [
        ("/.well-known/change-password", "/profile", 302),
        ("/developer-tools", "/config/tools", 301),
        ("/developer-tools/yaml", "/config/tools/yaml", 301),
        ("/developer-tools/state", "/config/tools/state", 301),
        ("/developer-tools/action", "/config/tools/action", 301),
        ("/developer-tools/template", "/config/tools/template", 301),
        ("/developer-tools/event", "/config/tools/event", 301),
        ("/developer-tools/statistics", "/config/tools/statistics", 301),
        ("/developer-tools/assist", "/config/tools/assist", 301),
        ("/developer-tools/debug", "/config/tools/debug", 301),
        ("/config/developer-tools", "/config/tools", 301),
        ("/config/developer-tools/yaml", "/config/tools/yaml", 301),
        ("/config/developer-tools/state", "/config/tools/state", 301),
        ("/config/developer-tools/action", "/config/tools/action", 301),
        ("/config/developer-tools/template", "/config/tools/template", 301),
        ("/config/developer-tools/event", "/config/tools/event", 301),
        ("/config/developer-tools/statistics", "/config/tools/statistics", 301),
        ("/config/developer-tools/assist", "/config/tools/assist", 301),
        ("/config/developer-tools/debug", "/config/tools/debug", 301),
        ("/shopping-list", "/todo", 301),
    ],
)
async def test_static_paths(
    mock_http_client: TestClient, from_url: str, to_url: str, expected_status: int
) -> None:
    """Test static paths."""
    resp = await mock_http_client.get(from_url, allow_redirects=False)
    assert resp.status == expected_status
    assert resp.headers["location"] == to_url


@pytest.mark.usefixtures("frontend_themes")
async def test_manifest_json(hass: HomeAssistant, mock_http_client: TestClient) -> None:
    """Test for fetching manifest.json."""
    resp = await mock_http_client.get("/manifest.json")
    assert resp.status == HTTPStatus.OK
    assert "cache-control" not in resp.headers

    json = await resp.json()
    assert json["theme_color"] == DEFAULT_THEME_COLOR

    await hass.services.async_call(
        DOMAIN,
        FrontendService.SET_THEME,
        {FrontendServiceArgument.NAME: "happy"},
        blocking=True,
    )
    await hass.async_block_till_done()

    resp = await mock_http_client.get("/manifest.json")
    assert resp.status == HTTPStatus.OK
    assert "cache-control" not in resp.headers

    json = await resp.json()
    assert json["theme_color"] != DEFAULT_THEME_COLOR


async def test_manifest_json_cors(mock_http_client: TestClient) -> None:
    """Test manifest.json is readable cross-origin.

    The landing page detects Core availability by reading manifest.json
    cross-origin when its request is redirected from the legacy HTTP port
    to the default port.
    """
    resp = await mock_http_client.get(
        "/manifest.json", headers={"Origin": "http://example.local:8123"}
    )
    assert resp.status == HTTPStatus.OK
    assert resp.headers["Access-Control-Allow-Origin"] == "http://example.local:8123"


async def test_static_path_cache(mock_http_client: TestClient) -> None:
    """Test static paths cache."""
    resp = await mock_http_client.get("/lovelace/default_view", allow_redirects=False)
    assert resp.status == 404

    resp = await mock_http_client.get("/frontend_latest/", allow_redirects=False)
    assert resp.status == 403

    resp = await mock_http_client.get(
        "/static/icons/favicon.ico", allow_redirects=False
    )
    assert resp.status == 200

    # and again to make sure the cache works
    resp = await mock_http_client.get(
        "/static/icons/favicon.ico", allow_redirects=False
    )
    assert resp.status == 200

    resp = await mock_http_client.get(
        "/static/fonts/roboto/Roboto-Bold.woff2", allow_redirects=False
    )
    assert resp.status == 200

    resp = await mock_http_client.get("/static/does-not-exist", allow_redirects=False)
    assert resp.status == 404

    # and again to make sure the cache works
    resp = await mock_http_client.get("/static/does-not-exist", allow_redirects=False)
    assert resp.status == 404


async def test_get_icons(ws_client: MockHAClientWebSocket) -> None:
    """Test get_icons command."""
    with patch(
        "homeassistant.components.frontend.async_get_icons",
        side_effect=lambda hass, category, integrations: {},
    ):
        await ws_client.send_json(
            {
                "id": 5,
                "type": "frontend/get_icons",
                "category": "entity_component",
            }
        )
        msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {"resources": {}}


async def test_get_icons_for_integrations(ws_client: MockHAClientWebSocket) -> None:
    """Test get_icons for integrations command."""
    with patch(
        "homeassistant.components.frontend.async_get_icons",
        side_effect=lambda hass, category, integrations: {
            integration: {} for integration in integrations
        },
    ):
        await ws_client.send_json(
            {
                "id": 5,
                "type": "frontend/get_icons",
                "integration": ["frontend", "http"],
                "category": "entity",
            }
        )
        msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert set(msg["result"]["resources"]) == {"frontend", "http"}


async def test_get_icons_for_integration_categories(
    ws_client: MockHAClientWebSocket,
) -> None:
    """Test get_icons gives the icons of the integration categories."""
    await ws_client.send_json(
        {
            "id": 5,
            "type": "frontend/get_icons",
            "integration": "homeassistant",
            "category": "integration_category",
        }
    )
    msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    energy = msg["result"]["resources"]["homeassistant"]["energy"]
    assert energy["default"] == "mdi:lightning-bolt"
    assert energy["subcategory"]["solar_batteries"] == {
        "default": "mdi:solar-power-variant"
    }


async def test_get_icons_for_integration_connectivity(
    ws_client: MockHAClientWebSocket,
) -> None:
    """Test get_icons gives the icons of the connectivity values."""
    await ws_client.send_json(
        {
            "id": 5,
            "type": "frontend/get_icons",
            "integration": "homeassistant",
            "category": "integration_connectivity",
        }
    )
    msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    connectivity = msg["result"]["resources"]["homeassistant"]
    assert connectivity["zigbee"] == {"default": "mdi:zigbee"}
    assert connectivity["matter"] == {"default": "mdi:matter"}


async def test_get_icons_for_single_integration(
    ws_client: MockHAClientWebSocket,
) -> None:
    """Test get_icons for integration command."""
    with patch(
        "homeassistant.components.frontend.async_get_icons",
        side_effect=lambda hass, category, integrations: {
            integration: {} for integration in integrations
        },
    ):
        await ws_client.send_json(
            {
                "id": 5,
                "type": "frontend/get_icons",
                "integration": "http",
                "category": "entity",
            }
        )
        msg = await ws_client.receive_json()

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {"resources": {"http": {}}}


async def test_www_local_dir(
    hass: HomeAssistant, tmp_path: Path, hass_client: ClientSessionGenerator
) -> None:
    """Test local www folder."""
    hass.config.config_dir = str(tmp_path)
    tmp_path_www = tmp_path / "www"
    x_txt_file = tmp_path_www / "x.txt"

    def _create_www_and_x_txt():
        tmp_path_www.mkdir()
        x_txt_file.write_text("any")

    await hass.async_add_executor_job(_create_www_and_x_txt)

    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_client()
    resp = await client.get("/local/x.txt")
    assert resp.status == HTTPStatus.OK


async def test_development_pr_and_github_token_inclusive() -> None:
    """Test that development_pr and github_token must both be set or neither."""
    # Both present - valid
    valid_config = {
        DOMAIN: {
            CONF_DEVELOPMENT_PR: 12345,
            CONF_GITHUB_TOKEN: "test_token",
        }
    }
    assert CONFIG_SCHEMA(valid_config)

    valid_config_empty: dict[str, dict[str, Any]] = {DOMAIN: {}}
    assert CONFIG_SCHEMA(valid_config_empty)

    invalid_config_pr_only = {
        DOMAIN: {
            CONF_DEVELOPMENT_PR: 12345,
        }
    }
    with pytest.raises(probatio.Invalid, match="some but not all"):
        CONFIG_SCHEMA(invalid_config_pr_only)

    invalid_config_token_only: dict[str, dict[str, Any]] = {
        DOMAIN: {CONF_GITHUB_TOKEN: "test_token"}
    }
    with pytest.raises(probatio.Invalid, match="some but not all"):
        CONFIG_SCHEMA(invalid_config_token_only)


async def test_setup_with_development_pr_and_token(
    hass: HomeAssistant,
    tmp_path: Path,
    mock_github_api,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test setup with both development_pr and github_token."""
    hass.config.config_dir = str(tmp_path)

    aioclient_mock.get(
        "https://api.github.com/artifact/download",
        content=b"fake zip data",
    )

    config = {
        DOMAIN: {
            CONF_DEVELOPMENT_PR: 12345,
            CONF_GITHUB_TOKEN: "test_token",
        }
    }

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    # Verify GitHub API was called
    assert mock_github_api.generic.call_count >= 2  # PR + workflow runs


async def test_setup_cleans_up_pr_cache_when_not_configured(
    hass: HomeAssistant,
    tmp_path: Path,
) -> None:
    """Test that PR cache is cleaned up when no PR is configured."""
    hass.config.config_dir = str(tmp_path)

    pr_cache_dir = tmp_path / ".cache" / "frontend" / "development_artifacts"
    pr_cache_dir.mkdir(parents=True)
    (pr_cache_dir / "test_file.txt").write_text("test")

    config: dict[str, dict[str, Any]] = {DOMAIN: {}}

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    assert not pr_cache_dir.exists()


async def test_setup_with_development_pr_unexpected_error(
    hass: HomeAssistant,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that setup handles unexpected errors during PR download gracefully."""
    hass.config.config_dir = str(tmp_path)

    with patch(
        "homeassistant.components.frontend.download_pr_artifact",
        side_effect=RuntimeError("Unexpected error"),
    ):
        config = {
            DOMAIN: {
                CONF_DEVELOPMENT_PR: 12345,
                CONF_GITHUB_TOKEN: "test_token",
            }
        }

        assert await async_setup_component(hass, DOMAIN, config)
        await hass.async_block_till_done()

        assert "Unexpected error downloading PR #12345" in caplog.text


async def test_update_panel(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test frontend/update_panel command."""
    # Verify initial state
    await ws_client.send_json({"id": 1, "type": "get_panels"})
    msg = await ws_client.receive_json()
    assert msg["result"]["light"]["icon"] == "mdi:lamps"
    assert msg["result"]["light"]["title"] == "light"
    assert msg["result"]["light"]["require_admin"] is False

    # Update the light panel
    events = async_capture_events(hass, EVENT_PANELS_UPDATED)
    await ws_client.send_json(
        {
            "id": 2,
            "type": "frontend/update_panel",
            "url_path": "light",
            "title": "My Lights",
            "icon": "mdi:lightbulb",
            "require_admin": True,
        }
    )
    msg = await ws_client.receive_json()
    assert msg["success"]
    assert len(events) == 1

    # Verify the panel was updated
    await ws_client.send_json({"id": 3, "type": "get_panels"})
    msg = await ws_client.receive_json()
    assert msg["result"]["light"]["icon"] == "mdi:lightbulb"
    assert msg["result"]["light"]["title"] == "My Lights"
    assert msg["result"]["light"]["require_admin"] is True


async def test_update_panel_partial(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test that partial updates only change specified properties."""
    # Update only title
    await ws_client.send_json(
        {
            "id": 1,
            "type": "frontend/update_panel",
            "url_path": "climate",
            "title": "HVAC",
        }
    )
    msg = await ws_client.receive_json()
    assert msg["success"]

    # Verify only title changed, others kept defaults
    await ws_client.send_json({"id": 2, "type": "get_panels"})
    msg = await ws_client.receive_json()
    assert msg["result"]["climate"]["title"] == "HVAC"
    assert msg["result"]["climate"]["icon"] == "mdi:home-thermometer"
    assert msg["result"]["climate"]["require_admin"] is False
    assert msg["result"]["climate"]["default_visible"] is True


async def test_update_panel_not_found(ws_client: MockHAClientWebSocket) -> None:
    """Test that non-existent panels are rejected."""
    await ws_client.send_json(
        {
            "id": 1,
            "type": "frontend/update_panel",
            "url_path": "nonexistent",
            "title": "Does Not Exist",
        }
    )
    msg = await ws_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"


async def test_update_panel_requires_admin(
    hass: HomeAssistant,
    ws_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test that non-admin users cannot update panels."""
    hass_admin_user.groups = []

    await ws_client.send_json(
        {
            "id": 1,
            "type": "frontend/update_panel",
            "url_path": "light",
            "title": "My Lights",
        }
    )
    msg = await ws_client.receive_json()
    assert not msg["success"]


@pytest.mark.usefixtures("ignore_frontend_deps")
async def test_update_panel_persists(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test that panel config is loaded from storage on startup."""
    hass_storage["frontend_panels"] = {
        "key": "frontend_panels",
        "version": 1,
        "data": {
            "light": {
                "title": "Saved Lights",
                "icon": "mdi:lamp",
                "require_admin": True,
            },
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "get_panels"})
    msg = await client.receive_json()
    assert msg["result"]["light"]["title"] == "Saved Lights"
    assert msg["result"]["light"]["icon"] == "mdi:lamp"
    assert msg["result"]["light"]["require_admin"] is True

    # Verify other panels still have defaults
    assert msg["result"]["climate"]["title"] == "climate"
    assert msg["result"]["climate"]["icon"] == "mdi:home-thermometer"


async def test_update_panel_reset_param(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test that setting a param to None resets it to the original value."""
    # First set a custom icon
    await ws_client.send_json(
        {
            "id": 1,
            "type": "frontend/update_panel",
            "url_path": "security",
            "icon": "mdi:shield",
        }
    )
    msg = await ws_client.receive_json()
    assert msg["success"]

    await ws_client.send_json({"id": 2, "type": "get_panels"})
    msg = await ws_client.receive_json()
    assert msg["result"]["security"]["icon"] == "mdi:shield"

    # Reset icon by setting to None — should restore original
    await ws_client.send_json(
        {
            "id": 3,
            "type": "frontend/update_panel",
            "url_path": "security",
            "icon": None,
        }
    )
    msg = await ws_client.receive_json()
    assert msg["success"]

    await ws_client.send_json({"id": 4, "type": "get_panels"})
    msg = await ws_client.receive_json()
    assert msg["result"]["security"]["icon"] == "mdi:security"


async def test_update_panel_toggle_show_in_sidebar(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test that show_in_sidebar is returned without altering title and icon."""
    # Verify initial state has title and icon
    await ws_client.send_json({"id": 1, "type": "get_panels"})
    msg = await ws_client.receive_json()
    assert msg["result"]["light"]["title"] == "light"
    assert msg["result"]["light"]["icon"] == "mdi:lamps"
    assert msg["result"]["light"]["show_in_sidebar"] is False

    # Show in sidebar
    await ws_client.send_json(
        {
            "id": 2,
            "type": "frontend/update_panel",
            "url_path": "light",
            "show_in_sidebar": True,
        }
    )
    msg = await ws_client.receive_json()
    assert msg["success"]

    # Title and icon should remain unchanged and show_in_sidebar should be True
    await ws_client.send_json({"id": 3, "type": "get_panels"})
    msg = await ws_client.receive_json()
    assert msg["result"]["light"]["title"] == "light"
    assert msg["result"]["light"]["icon"] == "mdi:lamps"
    assert msg["result"]["light"]["show_in_sidebar"] is True

    # Reset show_in_sidebar to panel default
    await ws_client.send_json(
        {
            "id": 4,
            "type": "frontend/update_panel",
            "url_path": "light",
            "show_in_sidebar": None,
        }
    )
    msg = await ws_client.receive_json()
    assert msg["success"]

    # show_in_sidebar should be restored to built-in default
    await ws_client.send_json({"id": 5, "type": "get_panels"})
    msg = await ws_client.receive_json()
    assert msg["result"]["light"]["title"] == "light"
    assert msg["result"]["light"]["icon"] == "mdi:lamps"
    assert msg["result"]["light"]["show_in_sidebar"] is False


async def test_panels_config_invalid_storage(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that corrupted panel storage is ignored with a warning."""
    hass_storage["frontend_panels"] = {
        "key": "frontend_panels",
        "version": 1,
        "data": "not_a_dict",
    }

    assert await async_setup_component(hass, DOMAIN, {})
    assert "Ignoring invalid panel storage data" in caplog.text

    client = await hass_ws_client(hass)

    # Panels should still load with defaults
    await client.send_json({"id": 1, "type": "get_panels"})
    msg = await client.receive_json()
    assert msg["result"]["light"]["title"] == "light"
    assert msg["result"]["light"]["icon"] == "mdi:lamps"
