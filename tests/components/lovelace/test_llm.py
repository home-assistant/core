"""Tests for the lovelace LLM tools."""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.frontend import DATA_PANELS_CONFIG
from homeassistant.components.lovelace import DOMAIN, dashboard
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

LIST_DASHBOARDS_TOOL = "lovelace__list_dashboards"
GET_DASHBOARD_CONFIG_TOOL = "lovelace__get_dashboard_config"
LIST_RESOURCES_TOOL = "lovelace__list_resources"

DASHBOARD_CONFIG = {
    "title": "Home",
    "views": [
        {
            "title": "Living room",
            "path": "living-room",
            "icon": "mdi:sofa",
            "type": "sections",
            "sections": [
                {"type": "grid", "cards": [{"type": "tile", "entity": "light.sofa"}]}
            ],
            "badges": [{"type": "entity", "entity": "sensor.temperature"}],
        },
        {
            "title": "Old view",
            "cards": [
                {"type": "entities", "entities": ["light.sofa"]},
                {"type": "markdown", "content": "Hello"},
            ],
        },
        {"title": "Areas", "subview": True, "strategy": {"type": "areas"}},
    ],
}
YAML_DASHBOARDS = {
    "yaml-panel": {
        "mode": "yaml",
        "filename": "panel.yaml",
        "title": "From a file",
        "icon": "mdi:file",
        "show_in_sidebar": False,
        "require_admin": True,
    }
}


@pytest.fixture(autouse=True)
def mock_onboarding_done() -> Generator[MagicMock]:
    """Mock that onboarding is done, so no default dashboards are created."""
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded",
        return_value=True,
    ) as mock_onboarding:
        yield mock_onboarding


@pytest.fixture
def stored_dashboard(hass_storage: dict[str, Any]) -> None:
    """Store one dashboard with a configuration and one without."""
    hass_storage[dashboard.DASHBOARDS_STORAGE_KEY] = {
        "version": 1,
        "key": dashboard.DASHBOARDS_STORAGE_KEY,
        "data": {
            "items": [
                {
                    "id": "home_panel",
                    "url_path": "home-panel",
                    "title": "Home",
                    "icon": "mdi:home",
                    "show_in_sidebar": True,
                    "require_admin": False,
                    "mode": "storage",
                },
                {
                    "id": "empty_panel",
                    "url_path": "empty-panel",
                    "title": "Empty",
                    "show_in_sidebar": True,
                    "require_admin": False,
                    "mode": "storage",
                },
            ]
        },
    }
    hass_storage[dashboard.CONFIG_STORAGE_KEY.format("home_panel")] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY.format("home_panel"),
        "data": {"config": DASHBOARD_CONFIG},
    }


async def _async_setup(hass: HomeAssistant, config: dict[str, Any]) -> None:
    """Set up the lovelace and the LLM integration."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
    assert await async_setup_component(hass, "llm", {})
    await hass.async_block_till_done()


async def _async_get_api(
    hass: HomeAssistant, hass_admin_user: MockUser, api_id: str
) -> llm.APIInstance:
    """Return an LLM API."""
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_call_tool(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    name: str,
    args: dict[str, Any] | None = None,
) -> Any:
    """Call a tool of the Home Assistant API."""
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    result = await llm_api.async_call_tool(
        llm.ToolInput(tool_name=name, tool_args=args or {})
    )
    return result.data


async def test_tool_exposure(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the tools are only exposed on the Home Assistant API."""
    await _async_setup(hass, {})
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [
        LIST_DASHBOARDS_TOOL,
        GET_DASHBOARD_CONFIG_TOOL,
        LIST_RESOURCES_TOOL,
    ]
    assert {
        tool.name: {
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=llm_api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in tools
    } == snapshot


async def test_list_dashboards_new_installation(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a new installation lists only the built-in dashboard."""
    await _async_setup(hass, {})

    assert await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL) == {
        "dashboards": [
            {
                "id": None,
                "url_path": "lovelace",
                "title": None,
                "icon": None,
                "show_in_sidebar": True,
                "require_admin": False,
                "mode": "storage",
            }
        ]
    }


@pytest.mark.usefixtures("stored_dashboard")
async def test_list_dashboards(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the dashboards from storage and from YAML are listed."""
    await _async_setup(hass, {"dashboards": YAML_DASHBOARDS})

    result = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)

    assert result == snapshot


@pytest.mark.usefixtures("stored_dashboard")
async def test_list_dashboards_panel_settings(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the panel settings of the user go over those of the dashboard."""
    await _async_setup(hass, {})
    hass.data[DATA_PANELS_CONFIG] = {
        "home-panel": {"title": "My home", "require_admin": True},
        "lovelace": {"icon": "mdi:view-dashboard", "show_in_sidebar": False},
    }

    result = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)

    assert result["dashboards"] == [
        {
            "id": "empty_panel",
            "url_path": "empty-panel",
            "title": "Empty",
            "icon": None,
            "show_in_sidebar": True,
            "require_admin": False,
            "mode": "storage",
        },
        {
            "id": "home_panel",
            "url_path": "home-panel",
            "title": "My home",
            "icon": "mdi:home",
            "show_in_sidebar": True,
            "require_admin": True,
            "mode": "storage",
        },
        {
            "id": None,
            "url_path": "lovelace",
            "title": None,
            "icon": "mdi:view-dashboard",
            "show_in_sidebar": False,
            "require_admin": False,
            "mode": "storage",
        },
    ]


async def test_list_dashboards_migrated_default(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_storage: dict[str, Any]
) -> None:
    """Test the built-in dashboard is listed once when it has an entry."""
    hass_storage[dashboard.CONFIG_STORAGE_KEY_DEFAULT] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        "data": {"config": DASHBOARD_CONFIG},
    }
    await _async_setup(hass, {})

    result = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)

    assert [
        (listed["id"], listed["url_path"], listed["title"])
        for listed in result["dashboards"]
    ] == [("lovelace", "lovelace", "Overview")]


@pytest.mark.usefixtures("stored_dashboard")
async def test_get_dashboard_config_overview(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the overview of a dashboard."""
    await _async_setup(hass, {})

    result = await _async_call_tool(
        hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": "home-panel"}
    )

    assert result == snapshot


@pytest.mark.usefixtures("stored_dashboard")
async def test_get_dashboard_config_view(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the full configuration of one view."""
    await _async_setup(hass, {})

    result = await _async_call_tool(
        hass,
        hass_admin_user,
        GET_DASHBOARD_CONFIG_TOOL,
        {"url_path": "home-panel", "view": 1},
    )

    assert result["view_config"] == DASHBOARD_CONFIG["views"][1]
    assert len(result["views"]) == 3


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize("url_path", ["empty-panel", "lovelace"])
async def test_get_dashboard_config_not_configured(
    hass: HomeAssistant, hass_admin_user: MockUser, url_path: str
) -> None:
    """Test a dashboard without a configuration."""
    await _async_setup(hass, {})

    result = await _async_call_tool(
        hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": url_path}
    )

    assert result == {"url_path": url_path, "mode": "storage", "configured": False}


async def test_get_dashboard_config_strategy(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a dashboard that is generated from a strategy, read from YAML."""
    with patch(
        "homeassistant.components.lovelace.dashboard.load_yaml_dict",
        return_value={"strategy": {"type": "map"}},
    ):
        await _async_setup(hass, {"dashboards": YAML_DASHBOARDS})
        result = await _async_call_tool(
            hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": "yaml-panel"}
        )

    assert result == {
        "url_path": "yaml-panel",
        "mode": "yaml",
        "configured": True,
        "title": None,
        "strategy": {"type": "map"},
        "views": [],
    }


@pytest.mark.parametrize(
    ("config", "views"),
    [
        pytest.param({"views": None}, [], id="views"),
        pytest.param(
            {
                "views": [
                    {"title": "Empty", "cards": None, "badges": None, "strategy": None}
                ]
            },
            [
                {
                    "index": 0,
                    "title": "Empty",
                    "path": None,
                    "icon": None,
                    "type": None,
                    "subview": False,
                    "strategy": None,
                    "sections": 0,
                    "cards": 0,
                    "badges": 0,
                }
            ],
            id="lists_of_a_view",
        ),
    ],
)
async def test_get_dashboard_config_keys_without_value(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    config: dict[str, Any],
    views: list[dict[str, Any]],
) -> None:
    """Test a YAML dashboard with keys that have no value."""
    with patch(
        "homeassistant.components.lovelace.dashboard.load_yaml_dict",
        return_value=config,
    ):
        await _async_setup(hass, {"dashboards": YAML_DASHBOARDS})
        result = await _async_call_tool(
            hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": "yaml-panel"}
        )

    assert result["views"] == views


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("args", "error"),
    [
        pytest.param(
            {"url_path": "no-panel"}, "Dashboard 'no-panel' not found", id="dashboard"
        ),
        pytest.param(
            {"url_path": "home-panel", "view": 3},
            "Dashboard 'home-panel' has no view with index 3",
            id="view",
        ),
    ],
)
async def test_get_dashboard_config_not_found(
    hass: HomeAssistant, hass_admin_user: MockUser, args: dict[str, Any], error: str
) -> None:
    """Test a dashboard or a view that does not exist."""
    await _async_setup(hass, {})

    with pytest.raises(HomeAssistantError, match=error):
        await _async_call_tool(hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, args)


@pytest.mark.parametrize(
    "args",
    [
        pytest.param({}, id="without_url_path"),
        pytest.param({"url_path": "home-panel", "view": -1}, id="negative_view"),
        pytest.param({"url_path": "home-panel", "view": "first"}, id="view_type"),
    ],
)
async def test_get_dashboard_config_invalid_arguments(
    hass: HomeAssistant, hass_admin_user: MockUser, args: dict[str, Any]
) -> None:
    """Test arguments that do not fit the schema of the tool."""
    await _async_setup(hass, {})

    with pytest.raises(probatio.Invalid):
        await _async_call_tool(hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, args)


async def test_list_resources_storage(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_storage: dict[str, Any]
) -> None:
    """Test the stored resources are loaded and listed."""
    hass_storage["lovelace_resources"] = {
        "version": 1,
        "key": "lovelace_resources",
        "data": {
            "items": [
                {"id": "abc", "type": "module", "url": "/local/card.js"},
                {"id": "def", "type": "css", "url": "/local/style.css"},
            ]
        },
    }
    await _async_setup(hass, {})

    assert await _async_call_tool(hass, hass_admin_user, LIST_RESOURCES_TOOL) == {
        "resources": [
            {"id": "abc", "type": "module", "url": "/local/card.js"},
            {"id": "def", "type": "css", "url": "/local/style.css"},
        ]
    }


async def test_list_resources_yaml(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the resources from YAML have no ID."""
    await _async_setup(
        hass,
        {
            "resource_mode": "yaml",
            "resources": [{"type": "js", "url": "/local/bla.js"}],
        },
    )

    assert await _async_call_tool(hass, hass_admin_user, LIST_RESOURCES_TOOL) == {
        "resources": [{"id": None, "type": "js", "url": "/local/bla.js"}]
    }


async def test_list_resources_safe_mode(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test no resources are listed in safe mode."""
    await _async_setup(
        hass,
        {
            "resource_mode": "yaml",
            "resources": [{"type": "js", "url": "/local/bla.js"}],
        },
    )
    hass.config.safe_mode = True

    assert await _async_call_tool(hass, hass_admin_user, LIST_RESOURCES_TOOL) == {
        "resources": []
    }
