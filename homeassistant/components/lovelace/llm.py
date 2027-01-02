"""LLM tools for the lovelace integration."""

from typing import TYPE_CHECKING, Any, override

import probatio

from homeassistant.components.frontend import DATA_PANELS_CONFIG
from homeassistant.components.llm import LLMTools
from homeassistant.const import CONF_ICON, CONF_ID, CONF_TYPE, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.config_editor import config_hash
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType, json_loads_object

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

# The parts of a view that the overview reads
_VIEW_SCHEMA = probatio.Schema(
    {
        probatio.Optional("sections"): probatio.Any(None, list),
        probatio.Optional("cards"): probatio.Any(None, list),
        probatio.Optional("badges"): probatio.Any(None, list),
        probatio.Optional("strategy"): probatio.Any(None, dict),
    },
    extra=probatio.ALLOW_EXTRA,
)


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


def _get_storage_dashboard(hass: HomeAssistant, url_path: str) -> LovelaceConfig:
    """Return a dashboard that can be changed or deleted."""
    dashboard = _get_dashboard(hass, url_path)
    # The built-in dashboard has no entry to change
    if dashboard.mode != MODE_STORAGE or not dashboard.config:
        raise HomeAssistantError(
            f"Dashboard '{url_path}' cannot be changed or deleted."
        )
    return dashboard


def _get_dashboard_id(hass: HomeAssistant, url_path: str) -> str:
    """Return the ID of a dashboard that can be changed or deleted."""
    config = _get_storage_dashboard(hass, url_path).config
    if TYPE_CHECKING:
        assert config is not None
    dashboard_id: str = config[CONF_ID]
    return dashboard_id


async def _async_load_views(
    dashboard: LovelaceConfig, url_path: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return the configuration of a dashboard and a copy of its views."""
    try:
        config = await dashboard.async_load(False)
    except ConfigNotFound:
        return {}, []
    if "strategy" in config:
        raise HomeAssistantError(
            f"Dashboard '{url_path}' is generated from a strategy and has no views."
        )
    return config, list(config.get("views") or [])


async def _async_save_views(
    dashboard: LovelaceConfig,
    url_path: str,
    config: dict[str, Any],
    views: list[dict[str, Any]],
) -> JsonObjectType:
    """Save the views of a dashboard and return the overview."""
    await dashboard.async_save({**config, "views": views})
    return {
        "url_path": url_path,
        "views": list[JsonValueType](
            _view_summary(index, view) for index, view in enumerate(views)
        ),
    }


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
        "config_version": config_hash(view),
    }


def _check_view_version(
    url_path: str, views: list[dict[str, Any]], index: int, config_version: str
) -> None:
    """Raise if the view at the index is not the one the caller read."""
    if index >= len(views):
        raise HomeAssistantError(
            f"Dashboard '{url_path}' has no view with index {index}."
        )
    if config_hash(views[index]) != config_version:
        raise HomeAssistantError(
            f"View {index} of dashboard '{url_path}' changed or moved. "
            "Read the dashboard again before changing the view."
        )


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
        "path, type and the number of sections, cards and badges, and the "
        "'config_version' that is required to replace or delete it. Give the "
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


class SaveDashboardViewTool(Tool):
    """LLM Tool to add or replace one view of a dashboard."""

    name = "lovelace__save_dashboard_view"
    title = "Save dashboard view"
    description = (
        "Add a view to a dashboard, or replace one view, by the URL path from "
        "lovelace__list_dashboards. 'view_config' is the full configuration "
        "of the view as a JSON object in a string, in the same format as "
        "'view_config' from lovelace__get_dashboard_config. Without 'view' "
        "the view is added after the last view. With the index of a view in "
        "'view' the new configuration replaces that view completely: to "
        "change a view, read it first, change it and save all of it, with "
        "the 'config_version' of that view from the overview. The tool "
        "refuses when the view changed or moved after it was read. The "
        "other views do not change. Only dashboards with the mode 'storage' "
        "and an 'id' can be changed, and not a dashboard that is generated "
        "from a strategy. Only use entities that exist, and only custom "
        "cards that lovelace__list_resources shows."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                CONF_URL_PATH, description="The URL path of the dashboard"
            ): str,
            probatio.Required(
                "view_config",
                description=(
                    "The configuration of the view, as a JSON object in a string"
                ),
            ): str,
            probatio.Optional(
                "view",
                description=(
                    "The index of the view to replace. Leave it out to add a view"
                ),
            ): probatio.All(int, probatio.Range(min=0)),
            probatio.Optional(
                "config_version",
                description=(
                    "The config_version of the view to replace, from "
                    "lovelace__get_dashboard_config. Required with 'view'"
                ),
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
        """Add or replace a view and return the overview of the views."""
        args = self.parameters(tool_input.tool_args)
        url_path = args[CONF_URL_PATH]
        try:
            view = json_loads_object(args["view_config"])
        except ValueError as err:
            raise HomeAssistantError(
                "'view_config' is not a JSON object in a string."
            ) from err
        _VIEW_SCHEMA(view)
        index: int | None = args.get("view")
        config_version: str | None = args.get("config_version")
        if index is not None and config_version is None:
            raise HomeAssistantError(
                "Give the 'config_version' of the view to replace it."
            )

        dashboard = _get_storage_dashboard(hass, url_path)
        config, views = await _async_load_views(dashboard, url_path)
        if index is None or config_version is None:
            index = len(views)
            views.append(view)
        else:
            _check_view_version(url_path, views, index, config_version)
            views[index] = view
        result = await _async_save_views(dashboard, url_path, config, views)
        result["saved_view"] = index
        return ToolResult(data=result)


class DeleteDashboardViewTool(Tool):
    """LLM Tool to delete one view of a dashboard."""

    name = "lovelace__delete_dashboard_view"
    title = "Delete dashboard view"
    description = (
        "Delete one view of a dashboard with all its sections and cards, by "
        "the URL path from lovelace__list_dashboards and the index and "
        "'config_version' of the view from lovelace__get_dashboard_config. "
        "The tool refuses when the view changed or moved after it was read. "
        "This cannot be undone. "
        "The views after it get a new index: the result has the new "
        "overview. Only dashboards with the mode 'storage' and an 'id' can "
        "be changed. Only delete a view when the user asks for it."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                CONF_URL_PATH, description="The URL path of the dashboard"
            ): str,
            probatio.Required(
                "view", description="The index of the view to delete"
            ): probatio.All(int, probatio.Range(min=0)),
            probatio.Required(
                "config_version",
                description=(
                    "The config_version of the view, from "
                    "lovelace__get_dashboard_config"
                ),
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
        """Delete a view and return the overview of the views."""
        args = self.parameters(tool_input.tool_args)
        url_path = args[CONF_URL_PATH]
        index = args["view"]
        dashboard = _get_storage_dashboard(hass, url_path)
        config, views = await _async_load_views(dashboard, url_path)
        _check_view_version(url_path, views, index, args["config_version"])
        del views[index]
        return ToolResult(
            data=await _async_save_views(dashboard, url_path, config, views)
        )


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
            SaveDashboardViewTool(),
            DeleteDashboardViewTool(),
            ListResourcesTool(),
        ]
    )
