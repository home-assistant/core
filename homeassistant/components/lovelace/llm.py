"""LLM tools for the lovelace integration."""

from typing import Any, override

import probatio

from homeassistant.components.frontend import DATA_PANELS_CONFIG
from homeassistant.components.llm import LLMTools
from homeassistant.const import CONF_ICON, CONF_ID, CONF_TYPE, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import (
    CONF_REQUIRE_ADMIN,
    CONF_SHOW_IN_SIDEBAR,
    CONF_TITLE,
    DOMAIN,
    LOVELACE_DATA,
    ConfigNotFound,
)
from .dashboard import LovelaceConfig


def _get_dashboard(hass: HomeAssistant, url_path: str) -> LovelaceConfig:
    """Return a dashboard by its URL path."""
    dashboards = hass.data[LOVELACE_DATA].dashboards
    if (dashboard := dashboards.get(url_path)) is not None:
        return dashboard
    # The built-in dashboard has no entry until it gets a configuration
    if url_path == DOMAIN:
        return dashboards[None]
    raise HomeAssistantError(f"Dashboard '{url_path}' not found.")


def _dashboard_summary(
    hass: HomeAssistant, dashboard: LovelaceConfig
) -> JsonObjectType:
    """Return what the list shows of a dashboard."""
    url_path = dashboard.url_path or DOMAIN
    # The sidebar shows the panel settings of the user over those of the dashboard
    config = {
        **(dashboard.config or {}),
        **hass.data.get(DATA_PANELS_CONFIG, {}).get(url_path, {}),
    }
    return {
        "id": config.get(CONF_ID),
        "url_path": url_path,
        "title": config.get(CONF_TITLE),
        "icon": config.get(CONF_ICON),
        "show_in_sidebar": config.get(CONF_SHOW_IN_SIDEBAR, True),
        "require_admin": config.get(CONF_REQUIRE_ADMIN, False),
        "mode": dashboard.mode,
    }


def _view_summary(index: int, view: dict[str, Any]) -> JsonObjectType:
    """Return what the overview shows of a view."""
    return {
        "index": index,
        "title": view.get("title"),
        "path": view.get("path"),
        "icon": view.get("icon"),
        "type": view.get("type"),
        "subview": view.get("subview", False),
        "strategy": (view.get("strategy") or {}).get("type"),
        "sections": len(view.get("sections") or []),
        "cards": len(view.get("cards") or []),
        "badges": len(view.get("badges") or []),
    }


class ListDashboardsTool(Tool):
    """LLM Tool to list the dashboards."""

    name = "lovelace__list_dashboards"
    title = "List dashboards"
    description = (
        "List the dashboards of Home Assistant, sorted by URL path. A dashboard "
        "is a page of the user interface that shows entities in views and "
        "cards. 'url_path' is the path of the dashboard in the address, and "
        "the other dashboard tools take it. 'mode' is 'storage' for a "
        "dashboard that the user can edit in the user interface: the other "
        "dashboards cannot be changed there. 'require_admin' says that only "
        "administrators can open the dashboard. The dashboard with the URL "
        "path 'lovelace' is the built-in Overview dashboard: it has no 'id' "
        "and no 'title' while the user has not changed it. Use "
        "lovelace__get_dashboard_config to read what a dashboard shows."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the dashboards."""
        dashboards = hass.data[LOVELACE_DATA].dashboards
        listed = [
            dashboard
            for url_path, dashboard in dashboards.items()
            if url_path is not None
        ]
        if DOMAIN not in dashboards:
            listed.append(dashboards[None])
        return ToolResult(
            data={
                "dashboards": list[JsonValueType](
                    _dashboard_summary(hass, dashboard)
                    for dashboard in sorted(
                        listed, key=lambda dashboard: dashboard.url_path or DOMAIN
                    )
                )
            }
        )


class GetDashboardConfigTool(Tool):
    """LLM Tool to read the configuration of a dashboard."""

    name = "lovelace__get_dashboard_config"
    title = "Get dashboard configuration"
    description = (
        "Read what a dashboard shows, by the URL path from "
        "lovelace__list_dashboards. Without 'view' it returns an overview: one "
        "entry for each view (a tab of the dashboard) with its index, title, "
        "path, type and the number of sections, cards and badges. Give the "
        "index of a view in 'view' to also get the full configuration of that "
        "view in 'view_config', with all its sections and cards. 'configured' "
        "is false for a dashboard without a configuration: Home Assistant "
        "then generates what it shows. 'strategy' is set when a dashboard or "
        "a view is generated from a strategy, for example a dashboard for the "
        "areas of the home: such a dashboard or view has no cards of its own."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "url_path", description="The URL path of the dashboard"
            ): str,
            probatio.Optional(
                "view",
                description="The index of the view to return the full configuration of",
            ): probatio.All(int, probatio.Range(min=0)),
        }
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the overview of a dashboard, or one of its views."""
        args = self.parameters(tool_input.tool_args)
        dashboard = _get_dashboard(hass, args["url_path"])
        result: JsonObjectType = {
            "url_path": args["url_path"],
            "mode": dashboard.mode,
            "configured": True,
        }
        try:
            config = await dashboard.async_load(False)
        except ConfigNotFound:
            result["configured"] = False
            return ToolResult(data=result)

        # A key without a value in a YAML file is None
        views: list[dict[str, Any]] = config.get("views") or []
        result["title"] = config.get("title")
        result["strategy"] = config.get("strategy")
        result["views"] = list[JsonValueType](
            _view_summary(index, view) for index, view in enumerate(views)
        )
        if (index := args.get("view")) is not None:
            if index >= len(views):
                raise HomeAssistantError(
                    f"Dashboard '{args['url_path']}' has no view with index {index}."
                )
            result["view_config"] = views[index]
        return ToolResult(data=result)


class ListResourcesTool(Tool):
    """LLM Tool to list the dashboard resources."""

    name = "lovelace__list_resources"
    title = "List dashboard resources"
    description = (
        "List the extra resources that the dashboards load: the JavaScript "
        "modules and stylesheets of custom cards and other additions that are "
        "not part of Home Assistant. 'type' is 'module' or 'js' for "
        "JavaScript and 'css' for a stylesheet. Use this to check which "
        "custom cards a dashboard can use. The list is empty in safe mode, "
        "where Home Assistant loads no resources."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the resources."""
        if hass.config.safe_mode:
            return ToolResult(data={"resources": []})

        resources = hass.data[LOVELACE_DATA].resources
        # The info loads the resources when they are not loaded yet
        await resources.async_get_info()
        return ToolResult(
            data={
                "resources": list[JsonValueType](
                    {
                        "id": resource.get(CONF_ID),
                        "type": resource[CONF_TYPE],
                        "url": resource[CONF_URL],
                    }
                    for resource in resources.async_items()
                )
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the lovelace LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[ListDashboardsTool(), GetDashboardConfigTool(), ListResourcesTool()]
    )
