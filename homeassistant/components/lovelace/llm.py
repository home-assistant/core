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

from . import _validate_url_slug
from .const import (
    CONF_REQUIRE_ADMIN,
    CONF_SHOW_IN_SIDEBAR,
    CONF_TITLE,
    CONF_URL_PATH,
    DOMAIN,
    LOVELACE_DATA,
    MODE_STORAGE,
    ConfigNotFound,
)
from .dashboard import DashboardsCollection, LovelaceConfig


def _get_dashboard(hass: HomeAssistant, url_path: str) -> LovelaceConfig:
    """Return a dashboard by its URL path."""
    dashboards = hass.data[LOVELACE_DATA].dashboards
    if (dashboard := dashboards.get(url_path)) is not None:
        return dashboard
    # The built-in dashboard has no entry until it gets a configuration
    if url_path == DOMAIN:
        return dashboards[None]
    raise HomeAssistantError(f"Dashboard '{url_path}' not found.")


def _get_collection(hass: HomeAssistant) -> DashboardsCollection:
    """Return the collection of the dashboards that can be changed."""
    if (collection := hass.data[LOVELACE_DATA].dashboards_collection) is None:
        raise HomeAssistantError("Dashboards cannot be changed in recovery mode.")
    return collection


def _get_dashboard_id(hass: HomeAssistant, url_path: str) -> str:
    """Return the ID of a dashboard that can be changed or deleted."""
    dashboard = _get_dashboard(hass, url_path)
    # The built-in dashboard has no entry to change
    if dashboard.mode != MODE_STORAGE or not dashboard.config:
        raise HomeAssistantError(
            f"Dashboard '{url_path}' cannot be changed or deleted."
        )
    dashboard_id: str = dashboard.config[CONF_ID]
    return dashboard_id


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


class CreateDashboardTool(Tool):
    """LLM Tool to create a dashboard."""

    name = "lovelace__create_dashboard"
    title = "Create dashboard"
    description = (
        "Create a new dashboard. 'url_path' is the path of the dashboard in "
        "the address: lowercase letters, digits and hyphens, with at least "
        "one hyphen, for example 'energy-overview'. It cannot be changed "
        "later, and it must not be in use. The new dashboard has no "
        "configuration: Home Assistant generates what it shows until it "
        "gets views. Only create a dashboard when the user asks for one."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                CONF_URL_PATH, description="The URL path of the new dashboard"
            ): probatio.All(str, _validate_url_slug),
            probatio.Required(
                CONF_TITLE, description="The name of the dashboard in the sidebar"
            ): str,
            probatio.Optional(
                CONF_ICON,
                description="The icon in the sidebar, for example 'mdi:flash'",
            ): str,
            probatio.Optional(
                CONF_SHOW_IN_SIDEBAR,
                description="Show the dashboard in the sidebar. Default: true",
            ): bool,
            probatio.Optional(
                CONF_REQUIRE_ADMIN,
                description=(
                    "Only administrators can open the dashboard. Default: false"
                ),
            ): bool,
        }
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Create a dashboard."""
        args = self.parameters(tool_input.tool_args)
        await _get_collection(hass).async_create_item(args)
        return ToolResult(
            data=_dashboard_summary(hass, _get_dashboard(hass, args[CONF_URL_PATH]))
        )


class UpdateDashboardTool(Tool):
    """LLM Tool to change the settings of a dashboard."""

    name = "lovelace__update_dashboard"
    title = "Update dashboard"
    description = (
        "Change the settings of a dashboard, by the URL path from "
        "lovelace__list_dashboards: its title, its icon, whether the sidebar "
        "shows it and whether only administrators can open it. Only the "
        "given settings change. This does not change what the dashboard "
        "shows, and the URL path cannot be changed. Only dashboards with the "
        "mode 'storage' and an 'id' can be changed."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                CONF_URL_PATH, description="The URL path of the dashboard"
            ): str,
            probatio.Optional(
                CONF_TITLE, description="The new name of the dashboard"
            ): str,
            probatio.Optional(
                CONF_ICON,
                description=(
                    "The new icon, for example 'mdi:flash'. An empty string "
                    "removes the icon"
                ),
            ): str,
            probatio.Optional(
                CONF_SHOW_IN_SIDEBAR, description="Show the dashboard in the sidebar"
            ): bool,
            probatio.Optional(
                CONF_REQUIRE_ADMIN,
                description="Only administrators can open the dashboard",
            ): bool,
        }
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Change the settings of a dashboard."""
        args = self.parameters(tool_input.tool_args)
        url_path = args.pop(CONF_URL_PATH)
        if not args:
            raise HomeAssistantError("Give at least one setting to change.")
        if args.get(CONF_ICON) == "":
            args[CONF_ICON] = None
        collection = _get_collection(hass)
        await collection.async_update_item(_get_dashboard_id(hass, url_path), args)
        return ToolResult(data=_dashboard_summary(hass, _get_dashboard(hass, url_path)))


class DeleteDashboardTool(Tool):
    """LLM Tool to delete a dashboard."""

    name = "lovelace__delete_dashboard"
    title = "Delete dashboard"
    description = (
        "Delete a dashboard, by the URL path from lovelace__list_dashboards. "
        "This also deletes all its views and cards, and it cannot be undone. "
        "Only dashboards with the mode 'storage' and an 'id' can be deleted. "
        "Only delete a dashboard when the user asks for it."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                CONF_URL_PATH, description="The URL path of the dashboard"
            ): str,
        }
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=False, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Delete a dashboard with its configuration."""
        args = self.parameters(tool_input.tool_args)
        url_path = args[CONF_URL_PATH]
        collection = _get_collection(hass)
        await collection.async_delete_item(_get_dashboard_id(hass, url_path))
        return ToolResult(data={"url_path": url_path})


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
        tools=[
            ListDashboardsTool(),
            GetDashboardConfigTool(),
            CreateDashboardTool(),
            UpdateDashboardTool(),
            DeleteDashboardTool(),
            ListResourcesTool(),
        ]
    )
