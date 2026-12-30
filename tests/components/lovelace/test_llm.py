"""Tests for the lovelace LLM tools."""

import asyncio
from collections.abc import Generator
import json
from typing import Any
from unittest.mock import MagicMock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import frontend
from homeassistant.components.frontend import DATA_PANELS_CONFIG
from homeassistant.components.lovelace import DOMAIN, dashboard
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.config_editor import config_hash
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component

LIST_DASHBOARDS_TOOL = "lovelace__list_dashboards"
GET_DASHBOARD_CONFIG_TOOL = "lovelace__get_dashboard_config"
CREATE_DASHBOARD_TOOL = "lovelace__create_dashboard"
UPDATE_DASHBOARD_TOOL = "lovelace__update_dashboard"
DELETE_DASHBOARD_TOOL = "lovelace__delete_dashboard"
SAVE_DASHBOARD_VIEW_TOOL = "lovelace__save_dashboard_view"
DELETE_DASHBOARD_VIEW_TOOL = "lovelace__delete_dashboard_view"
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
OLD_VIEW_VERSION = config_hash(DASHBOARD_CONFIG["views"][1])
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
        CREATE_DASHBOARD_TOOL,
        UPDATE_DASHBOARD_TOOL,
        DELETE_DASHBOARD_TOOL,
        SAVE_DASHBOARD_VIEW_TOOL,
        DELETE_DASHBOARD_VIEW_TOOL,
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
                    "config_version": "ce0620db6c26",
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


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(
            {"url_path": "energy-overview", "title": "Energy"},
            {
                "id": "energy_overview",
                "url_path": "energy-overview",
                "title": "Energy",
                "icon": None,
                "show_in_sidebar": True,
                "require_admin": False,
                "mode": "storage",
            },
            id="defaults",
        ),
        pytest.param(
            {
                "url_path": "energy-overview",
                "title": "Energy",
                "icon": "mdi:flash",
                "show_in_sidebar": False,
                "require_admin": True,
            },
            {
                "id": "energy_overview",
                "url_path": "energy-overview",
                "title": "Energy",
                "icon": "mdi:flash",
                "show_in_sidebar": False,
                "require_admin": True,
                "mode": "storage",
            },
            id="all_settings",
        ),
    ],
)
async def test_create_dashboard(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    args: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test creating a dashboard."""
    await _async_setup(hass, {})

    result = await _async_call_tool(hass, hass_admin_user, CREATE_DASHBOARD_TOOL, args)

    assert result == expected
    listed = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)
    assert expected in listed["dashboards"]
    assert "energy-overview" in hass.data[frontend.DATA_PANELS]


@pytest.mark.usefixtures("stored_dashboard")
async def test_create_dashboard_url_path_in_use(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test creating a dashboard with a URL path that is in use."""
    await _async_setup(hass, {})

    with pytest.raises(HomeAssistantError, match="already in use"):
        await _async_call_tool(
            hass,
            hass_admin_user,
            CREATE_DASHBOARD_TOOL,
            {"url_path": "home-panel", "title": "Second home"},
        )


@pytest.mark.parametrize(
    "args",
    [
        pytest.param({"url_path": "energy-overview"}, id="without_title"),
        pytest.param({"title": "Energy"}, id="without_url_path"),
        pytest.param({"url_path": "energy", "title": "Energy"}, id="no_hyphen"),
        pytest.param({"url_path": "lovelace", "title": "Energy"}, id="built_in"),
        pytest.param({"url_path": "Energy-Overview", "title": "Energy"}, id="no_slug"),
        pytest.param(
            {"url_path": "energy-overview", "title": "Energy", "icon": "flash"},
            id="icon_without_prefix",
        ),
    ],
)
async def test_create_dashboard_invalid_arguments(
    hass: HomeAssistant, hass_admin_user: MockUser, args: dict[str, Any]
) -> None:
    """Test creating a dashboard with arguments that are not valid."""
    await _async_setup(hass, {})

    with pytest.raises(probatio.Invalid):
        await _async_call_tool(hass, hass_admin_user, CREATE_DASHBOARD_TOOL, args)

    listed = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)
    assert [item["url_path"] for item in listed["dashboards"]] == ["lovelace"]


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("args", "changes"),
    [
        pytest.param({"title": "New home"}, {"title": "New home"}, id="title"),
        pytest.param({"icon": "mdi:flash"}, {"icon": "mdi:flash"}, id="icon"),
        pytest.param({"icon": ""}, {"icon": None}, id="remove_icon"),
        pytest.param(
            {"show_in_sidebar": False, "require_admin": True},
            {"show_in_sidebar": False, "require_admin": True},
            id="sidebar_and_admin",
        ),
    ],
)
async def test_update_dashboard(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    args: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    """Test changing the settings of a dashboard."""
    await _async_setup(hass, {})
    expected = {
        "id": "home_panel",
        "url_path": "home-panel",
        "title": "Home",
        "icon": "mdi:home",
        "show_in_sidebar": True,
        "require_admin": False,
        "mode": "storage",
        **changes,
    }

    result = await _async_call_tool(
        hass, hass_admin_user, UPDATE_DASHBOARD_TOOL, {"url_path": "home-panel", **args}
    )

    assert result == expected
    listed = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)
    assert expected in listed["dashboards"]
    # The configuration of the dashboard stays
    config = await _async_call_tool(
        hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": "home-panel"}
    )
    assert len(config["views"]) == 3


@pytest.mark.usefixtures("stored_dashboard")
async def test_delete_dashboard(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_storage: dict[str, Any]
) -> None:
    """Test deleting a dashboard with its configuration."""
    await _async_setup(hass, {})
    config_key = dashboard.CONFIG_STORAGE_KEY.format("home_panel")
    # The configuration is in the storage only after it is loaded
    await _async_call_tool(
        hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": "home-panel"}
    )
    assert config_key in hass_storage

    result = await _async_call_tool(
        hass, hass_admin_user, DELETE_DASHBOARD_TOOL, {"url_path": "home-panel"}
    )

    assert result == {"url_path": "home-panel"}
    listed = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)
    assert [item["url_path"] for item in listed["dashboards"]] == [
        "empty-panel",
        "lovelace",
    ]
    assert "home-panel" not in hass.data[frontend.DATA_PANELS]
    assert config_key not in hass_storage


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        pytest.param(UPDATE_DASHBOARD_TOOL, {"title": "New"}, id="update"),
        pytest.param(DELETE_DASHBOARD_TOOL, {}, id="delete"),
    ],
)
@pytest.mark.parametrize(
    ("url_path", "error"),
    [
        pytest.param("yaml-panel", "'yaml-panel' cannot be changed", id="not_storage"),
        pytest.param("lovelace", "'lovelace' cannot be changed", id="built_in"),
        pytest.param("no-panel", "'no-panel' not found", id="unknown"),
    ],
)
async def test_change_dashboard_refused(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    tool: str,
    args: dict[str, Any],
    url_path: str,
    error: str,
) -> None:
    """Test dashboards that the tools cannot change or delete."""
    await _async_setup(hass, {"dashboards": YAML_DASHBOARDS})
    before = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)

    with pytest.raises(HomeAssistantError, match=error):
        await _async_call_tool(
            hass, hass_admin_user, tool, {"url_path": url_path, **args}
        )

    after = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)
    assert after == before


@pytest.mark.usefixtures("stored_dashboard")
async def test_update_dashboard_without_changes(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test an update that gives no setting."""
    await _async_setup(hass, {})

    with pytest.raises(HomeAssistantError, match="at least one setting"):
        await _async_call_tool(
            hass, hass_admin_user, UPDATE_DASHBOARD_TOOL, {"url_path": "home-panel"}
        )


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        pytest.param(UPDATE_DASHBOARD_TOOL, {}, id="update_without_url_path"),
        pytest.param(
            UPDATE_DASHBOARD_TOOL,
            {"url_path": "home-panel", "icon": "flash"},
            id="update_icon_without_prefix",
        ),
        pytest.param(
            UPDATE_DASHBOARD_TOOL,
            {"url_path": "home-panel", "show_in_sidebar": "no"},
            id="update_sidebar_type",
        ),
        pytest.param(
            UPDATE_DASHBOARD_TOOL,
            {"url_path": "home-panel", "mode": "yaml"},
            id="update_unknown_setting",
        ),
        pytest.param(DELETE_DASHBOARD_TOOL, {}, id="delete_without_url_path"),
    ],
)
async def test_change_dashboard_invalid_arguments(
    hass: HomeAssistant, hass_admin_user: MockUser, tool: str, args: dict[str, Any]
) -> None:
    """Test arguments that do not fit the schema of the tools."""
    await _async_setup(hass, {})
    before = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)

    with pytest.raises(probatio.Invalid):
        await _async_call_tool(hass, hass_admin_user, tool, args)

    after = await _async_call_tool(hass, hass_admin_user, LIST_DASHBOARDS_TOOL)
    assert after == before


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        pytest.param(
            CREATE_DASHBOARD_TOOL,
            {"url_path": "energy-overview", "title": "Energy"},
            id="create",
        ),
        pytest.param(
            UPDATE_DASHBOARD_TOOL,
            {"url_path": "home-panel", "title": "New"},
            id="update",
        ),
        pytest.param(DELETE_DASHBOARD_TOOL, {"url_path": "home-panel"}, id="delete"),
    ],
)
async def test_change_dashboard_recovery_mode(
    hass: HomeAssistant, hass_admin_user: MockUser, tool: str, args: dict[str, Any]
) -> None:
    """Test that recovery mode changes no dashboard."""
    hass.config.recovery_mode = True
    await _async_setup(hass, {})

    with pytest.raises(HomeAssistantError, match="recovery mode"):
        await _async_call_tool(hass, hass_admin_user, tool, args)


async def _async_view_version(
    hass: HomeAssistant, hass_admin_user: MockUser, url_path: str, index: int
) -> str:
    """Return the version of a view from the overview."""
    config = await _async_call_tool(
        hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": url_path}
    )
    return config["views"][index]["config_version"]


NEW_VIEW = {
    "title": "Energy",
    "path": "energy",
    "type": "sections",
    "sections": [
        {"type": "grid", "cards": [{"type": "tile", "entity": "sensor.power"}]}
    ],
}
NEW_VIEW_SUMMARY = {
    "title": "Energy",
    "path": "energy",
    "icon": None,
    "type": "sections",
    "subview": False,
    "strategy": None,
    "sections": 1,
    "cards": 0,
    "badges": 0,
    "config_version": "7263e596202e",
}


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("url_path", "args", "saved_view", "titles"),
    [
        pytest.param(
            "home-panel",
            {},
            3,
            ["Living room", "Old view", "Areas", "Energy"],
            id="add",
        ),
        pytest.param(
            "home-panel",
            {"view": 1, "config_version": OLD_VIEW_VERSION},
            1,
            ["Living room", "Energy", "Areas"],
            id="replace",
        ),
        pytest.param("empty-panel", {}, 0, ["Energy"], id="no_configuration"),
    ],
)
async def test_save_dashboard_view(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    url_path: str,
    args: dict[str, Any],
    saved_view: int,
    titles: list[str],
) -> None:
    """Test adding and replacing a view."""
    await _async_setup(hass, {})

    result = await _async_call_tool(
        hass,
        hass_admin_user,
        SAVE_DASHBOARD_VIEW_TOOL,
        {"url_path": url_path, "view_config": json.dumps(NEW_VIEW), **args},
    )

    assert result["url_path"] == url_path
    assert result["saved_view"] == saved_view
    assert [view["title"] for view in result["views"]] == titles
    assert result["views"][saved_view] == {"index": saved_view, **NEW_VIEW_SUMMARY}

    config = await _async_call_tool(
        hass,
        hass_admin_user,
        GET_DASHBOARD_CONFIG_TOOL,
        {"url_path": url_path, "view": saved_view},
    )
    assert config["configured"] is True
    assert config["views"] == result["views"]
    assert config["view_config"] == NEW_VIEW


@pytest.mark.usefixtures("stored_dashboard")
async def test_save_dashboard_view_parallel(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    hass_storage: dict[str, Any],
) -> None:
    """Test that views added at the same time to a new dashboard are all saved."""
    await _async_setup(hass, {})
    load_data = Store._async_load_data

    async def _load_data(store: Store[Any]) -> Any:
        # The storage mock does not suspend, reading a file does
        await asyncio.sleep(0)
        return await load_data(store)

    with patch.object(Store, "_async_load_data", _load_data):
        await asyncio.gather(
            *(
                _async_call_tool(
                    hass,
                    hass_admin_user,
                    SAVE_DASHBOARD_VIEW_TOOL,
                    {
                        "url_path": "empty-panel",
                        "view_config": json.dumps({"title": title}),
                    },
                )
                for title in ("First", "Second")
            )
        )

    config = await _async_call_tool(
        hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": "empty-panel"}
    )
    assert [view["title"] for view in config["views"]] == ["First", "Second"]
    stored = hass_storage[dashboard.CONFIG_STORAGE_KEY.format("empty_panel")]
    assert stored["data"]["config"]["views"] == [
        {"title": "First"},
        {"title": "Second"},
    ]


@pytest.mark.usefixtures("stored_dashboard")
async def test_save_dashboard_view_keeps_other_settings(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test that the other keys and views of the configuration stay."""
    await _async_setup(hass, {})

    await _async_call_tool(
        hass,
        hass_admin_user,
        SAVE_DASHBOARD_VIEW_TOOL,
        {
            "url_path": "home-panel",
            "view_config": json.dumps(NEW_VIEW),
            "view": 1,
            "config_version": await _async_view_version(
                hass, hass_admin_user, "home-panel", 1
            ),
        },
    )

    stored = await hass.data[LOVELACE_DATA].dashboards["home-panel"].async_load(False)
    assert stored == {
        "title": "Home",
        "views": [
            DASHBOARD_CONFIG["views"][0],
            NEW_VIEW,
            DASHBOARD_CONFIG["views"][2],
        ],
    }


@pytest.mark.usefixtures("stored_dashboard")
async def test_delete_dashboard_view(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test deleting a view."""
    await _async_setup(hass, {})

    result = await _async_call_tool(
        hass,
        hass_admin_user,
        DELETE_DASHBOARD_VIEW_TOOL,
        {
            "url_path": "home-panel",
            "view": 0,
            "config_version": await _async_view_version(
                hass, hass_admin_user, "home-panel", 0
            ),
        },
    )

    assert result["url_path"] == "home-panel"
    assert [(view["index"], view["title"]) for view in result["views"]] == [
        (0, "Old view"),
        (1, "Areas"),
    ]
    config = await _async_call_tool(
        hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": "home-panel"}
    )
    assert config["title"] == "Home"
    assert config["views"] == result["views"]


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL, {"view_config": json.dumps(NEW_VIEW)}, id="save"
        ),
        pytest.param(DELETE_DASHBOARD_VIEW_TOOL, {}, id="delete"),
    ],
)
async def test_change_dashboard_view_moved(
    hass: HomeAssistant, hass_admin_user: MockUser, tool: str, args: dict[str, Any]
) -> None:
    """Test a view that moved after it was read is not replaced or deleted."""
    await _async_setup(hass, {})
    moved = {
        "url_path": "home-panel",
        "view": 1,
        "config_version": await _async_view_version(
            hass, hass_admin_user, "home-panel", 1
        ),
    }
    await _async_call_tool(
        hass,
        hass_admin_user,
        DELETE_DASHBOARD_VIEW_TOOL,
        {
            "url_path": "home-panel",
            "view": 0,
            "config_version": await _async_view_version(
                hass, hass_admin_user, "home-panel", 0
            ),
        },
    )

    with pytest.raises(HomeAssistantError, match="changed or moved"):
        await _async_call_tool(hass, hass_admin_user, tool, {**moved, **args})

    stored = await hass.data[LOVELACE_DATA].dashboards["home-panel"].async_load(False)
    assert stored["views"] == DASHBOARD_CONFIG["views"][1:]


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL, {"view_config": json.dumps(NEW_VIEW)}, id="save"
        ),
        pytest.param(
            DELETE_DASHBOARD_VIEW_TOOL,
            {"view": 0, "config_version": "abc"},
            id="delete",
        ),
    ],
)
@pytest.mark.parametrize(
    ("url_path", "error"),
    [
        pytest.param("yaml-panel", "'yaml-panel' cannot be changed", id="not_storage"),
        pytest.param("lovelace", "'lovelace' cannot be changed", id="built_in"),
        pytest.param("no-panel", "'no-panel' not found", id="unknown"),
        pytest.param("areas-panel", "generated from a strategy", id="strategy"),
    ],
)
async def test_change_dashboard_view_refused(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    hass_storage: dict[str, Any],
    tool: str,
    args: dict[str, Any],
    url_path: str,
    error: str,
) -> None:
    """Test dashboards of which the tools cannot change the views."""
    strategy_config = {"strategy": {"type": "areas"}}
    hass_storage[dashboard.DASHBOARDS_STORAGE_KEY]["data"]["items"].append(
        {
            "id": "areas_panel",
            "url_path": "areas-panel",
            "title": "Areas",
            "show_in_sidebar": True,
            "require_admin": False,
            "mode": "storage",
        }
    )
    hass_storage[dashboard.CONFIG_STORAGE_KEY.format("areas_panel")] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY.format("areas_panel"),
        "data": {"config": strategy_config},
    }
    await _async_setup(hass, {"dashboards": YAML_DASHBOARDS})

    with pytest.raises(HomeAssistantError, match=error):
        await _async_call_tool(
            hass, hass_admin_user, tool, {"url_path": url_path, **args}
        )

    dashboards = hass.data[LOVELACE_DATA].dashboards
    assert await dashboards["areas-panel"].async_load(False) == strategy_config
    with pytest.raises(dashboard.ConfigNotFound):
        await dashboards[None].async_load(False)


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    ("tool", "args", "error"),
    [
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"view_config": json.dumps(NEW_VIEW), "view": 3, "config_version": "abc"},
            "no view with index 3",
            id="save_unknown_view",
        ),
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"view_config": json.dumps(NEW_VIEW), "view": 1},
            "Give the 'config_version'",
            id="save_without_config_version",
        ),
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"view_config": json.dumps(NEW_VIEW), "view": 1, "config_version": "abc"},
            "View 1 of dashboard 'home-panel' changed or moved",
            id="save_other_config_version",
        ),
        pytest.param(
            DELETE_DASHBOARD_VIEW_TOOL,
            {"view": 1, "config_version": "abc"},
            "View 1 of dashboard 'home-panel' changed or moved",
            id="delete_other_config_version",
        ),
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"view_config": "{not json"},
            "not a JSON object",
            id="save_no_json",
        ),
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"view_config": json.dumps([NEW_VIEW])},
            "not a JSON object",
            id="save_json_list",
        ),
        pytest.param(
            DELETE_DASHBOARD_VIEW_TOOL,
            {"view": 3, "config_version": "abc"},
            "no view with index 3",
            id="delete_unknown_view",
        ),
    ],
)
async def test_change_dashboard_view_errors(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    tool: str,
    args: dict[str, Any],
    error: str,
) -> None:
    """Test a view that does not exist and a configuration that is not valid."""
    await _async_setup(hass, {})

    with pytest.raises(HomeAssistantError, match=error):
        await _async_call_tool(
            hass, hass_admin_user, tool, {"url_path": "home-panel", **args}
        )

    stored = await hass.data[LOVELACE_DATA].dashboards["home-panel"].async_load(False)
    assert stored == DASHBOARD_CONFIG


@pytest.mark.usefixtures("stored_dashboard")
@pytest.mark.parametrize(
    "view",
    [
        pytest.param({"cards": 1}, id="cards"),
        pytest.param({"sections": {"type": "grid"}}, id="sections"),
        pytest.param({"badges": "entity"}, id="badges"),
        pytest.param({"strategy": "areas"}, id="strategy"),
    ],
)
async def test_save_dashboard_view_invalid_view(
    hass: HomeAssistant, hass_admin_user: MockUser, view: dict[str, Any]
) -> None:
    """Test a view that the overview cannot read is not saved."""
    await _async_setup(hass, {})

    with pytest.raises(probatio.Invalid):
        await _async_call_tool(
            hass,
            hass_admin_user,
            SAVE_DASHBOARD_VIEW_TOOL,
            {"url_path": "home-panel", "view_config": json.dumps(view)},
        )

    config = await _async_call_tool(
        hass, hass_admin_user, GET_DASHBOARD_CONFIG_TOOL, {"url_path": "home-panel"}
    )
    assert len(config["views"]) == 3


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"url_path": "home-panel"},
            id="save_without_view_config",
        ),
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"view_config": "{}"},
            id="save_without_url_path",
        ),
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"url_path": "home-panel", "view_config": NEW_VIEW},
            id="save_view_config_type",
        ),
        pytest.param(
            SAVE_DASHBOARD_VIEW_TOOL,
            {"url_path": "home-panel", "view_config": "{}", "view": -1},
            id="save_negative_view",
        ),
        pytest.param(
            DELETE_DASHBOARD_VIEW_TOOL,
            {"url_path": "home-panel", "config_version": "abc"},
            id="delete_without_view",
        ),
        pytest.param(
            DELETE_DASHBOARD_VIEW_TOOL,
            {"url_path": "home-panel", "view": -1, "config_version": "abc"},
            id="delete_negative_view",
        ),
        pytest.param(
            DELETE_DASHBOARD_VIEW_TOOL,
            {"url_path": "home-panel", "view": 0},
            id="delete_without_config_version",
        ),
    ],
)
async def test_change_dashboard_view_invalid_arguments(
    hass: HomeAssistant, hass_admin_user: MockUser, tool: str, args: dict[str, Any]
) -> None:
    """Test arguments that do not fit the schema of the view tools."""
    await _async_setup(hass, {})

    with pytest.raises(probatio.Invalid):
        await _async_call_tool(hass, hass_admin_user, tool, args)
