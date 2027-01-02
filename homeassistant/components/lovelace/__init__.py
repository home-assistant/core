"""Support for the Lovelace UI."""

import asyncio
from collections.abc import Awaitable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
import logging
import os
from typing import Any

import probatio

from homeassistant.components import frontend, onboarding, websocket_api
from homeassistant.const import CONF_FILENAME, CONF_ICON, CONF_MODE, CONF_RESOURCES
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import collection, config_validation as cv
from homeassistant.helpers.deprecation import (
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

from . import dashboard, resources, websocket
from .const import (
    _DEPRECATED_SERVICE_RELOAD_RESOURCES as _DEPRECATED_SERVICE_RELOAD_RESOURCES,
    CONF_ALLOW_SINGLE_WORD,
    CONF_REQUIRE_ADMIN,
    CONF_RESOURCE_MODE,
    CONF_SHOW_IN_SIDEBAR,
    CONF_TITLE,
    CONF_URL_PATH,
    DASHBOARD_BASE_CREATE_FIELDS,
    DEFAULT_ICON,
    DOMAIN,
    LOVELACE_DATA,
    MODE_STORAGE,
    MODE_YAML,
    RESOURCE_CREATE_FIELDS,
    RESOURCE_SCHEMA,
    RESOURCE_UPDATE_FIELDS,
    STORAGE_DASHBOARD_CREATE_FIELDS,
    STORAGE_DASHBOARD_UPDATE_FIELDS,
    LovelaceService,
)
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "CONF_ICON",
    "CONF_REQUIRE_ADMIN",
    "CONF_SHOW_IN_SIDEBAR",
    "CONF_TITLE",
    "CONF_URL_PATH",
    "DOMAIN",
    "LOVELACE_DATA",
    "MODE_STORAGE",
    "SERVICE_RELOAD_RESOURCES",
    "LovelaceData",
    "LovelaceService",
]


def _validate_url_slug(value: Any) -> str:
    """Validate value is a valid url slug."""
    if value is None:
        raise probatio.Invalid("Slug should not be None")
    if value != "lovelace" and "-" not in value:
        raise probatio.Invalid("Url path needs to contain a hyphen (-)")
    str_value = str(value)
    slg = slugify(str_value, separator="-")
    if str_value == slg:
        return str_value
    raise probatio.Invalid(f"invalid slug {value} (try {slg})")


CONF_DASHBOARDS = "dashboards"

YAML_DASHBOARD_SCHEMA = probatio.Schema(
    {
        **DASHBOARD_BASE_CREATE_FIELDS,
        probatio.Required(CONF_MODE): MODE_YAML,
        probatio.Required(CONF_FILENAME): cv.path,
    }
)

CONFIG_SCHEMA = probatio.Schema(
    {
        probatio.Optional(DOMAIN, default={}): probatio.All(
            # Failing validation would also stop the frontend, which depends on lovelace
            cv.removed(CONF_MODE, raise_if_present=False),
            probatio.Schema(
                {
                    probatio.Optional(
                        CONF_RESOURCE_MODE, default=MODE_STORAGE
                    ): probatio.All(
                        probatio.Lower, probatio.In([MODE_YAML, MODE_STORAGE])
                    ),
                    probatio.Optional(CONF_DASHBOARDS): cv.schema_with_slug_keys(
                        YAML_DASHBOARD_SCHEMA,
                        slug_validator=_validate_url_slug,
                    ),
                    probatio.Optional(CONF_RESOURCES): [RESOURCE_SCHEMA],
                }
            ),
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


@dataclass
class LovelaceData:
    """Dataclass to store information in hass.data."""

    resource_mode: str  # The mode used for resources (yaml or storage)
    dashboards: dict[str | None, dashboard.LovelaceConfig]
    resources: resources.ResourceYAMLCollection | resources.ResourceStorageCollection
    yaml_dashboards: dict[str | None, ConfigType]
    # None in recovery mode, where the stored dashboards are not loaded
    dashboards_collection: dashboard.DashboardsCollection | None = None


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Lovelace commands."""
    yaml_resources = config[DOMAIN].get(CONF_RESOURCES)
    resource_mode = config[DOMAIN][CONF_RESOURCE_MODE]

    resource_collection: (
        resources.ResourceYAMLCollection | resources.ResourceStorageCollection
    )
    default_config = dashboard.LovelaceStorage(hass, None)

    # Load resources based on resource_mode
    if resource_mode == MODE_YAML:
        resource_collection = await resources.create_yaml_resource_col(
            hass, yaml_resources
        )

        # Register lovelace/resources for backwards compatibility, remove in
        # Home Assistant Core 2025.1
        for command in ("lovelace/resources", "lovelace/resources/list"):
            websocket_api.async_register_command(
                hass,
                command,
                websocket.websocket_lovelace_resources,
                websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend(
                    {"type": command},
                ),
            )

    else:
        if yaml_resources is not None:
            _LOGGER.warning(
                "Lovelace is running in storage mode. Define resources via user"
                " interface"
            )

        resource_collection = resources.ResourceStorageCollection(hass, default_config)

        resources.ResourceStorageCollectionWebsocket(
            resource_collection,
            "lovelace/resources",
            "resource",
            RESOURCE_CREATE_FIELDS,
            RESOURCE_UPDATE_FIELDS,
        ).async_setup(hass)

    websocket_api.async_register_command(hass, websocket.websocket_lovelace_info)
    websocket_api.async_register_command(hass, websocket.websocket_lovelace_config)
    websocket_api.async_register_command(hass, websocket.websocket_lovelace_save_config)
    websocket_api.async_register_command(
        hass, websocket.websocket_lovelace_delete_config
    )

    yaml_dashboards = config[DOMAIN].get(CONF_DASHBOARDS, {})

    hass.data[LOVELACE_DATA] = LovelaceData(
        resource_mode=resource_mode,
        # We store a dictionary mapping url_path: config. None is the default.
        dashboards={None: default_config},
        resources=resource_collection,
        yaml_dashboards=yaml_dashboards,
    )

    async_setup_services(hass)

    if hass.config.recovery_mode:
        return True

    # A renamed dashboard is still registered under its previous url path.
    storage_url_paths: dict[str, str] = {}
    # Another integration can own the url path of a stored dashboard.
    registered_panels: set[str] = set()
    # Keeps quick successive renames migrating default panels in order.
    default_panel_lock = asyncio.Lock()

    async def storage_dashboard_changed(
        change_type: str, item_id: str, item: dict
    ) -> None:
        """Handle a storage dashboard change."""
        url_path = item[CONF_URL_PATH]

        if change_type == collection.CHANGE_REMOVED:
            storage_url_paths.pop(item_id, None)
            if item_id in registered_panels:
                registered_panels.remove(item_id)
                frontend.async_remove_panel(hass, url_path)
            await hass.data[LOVELACE_DATA].dashboards.pop(url_path).async_delete()
            # Re-register default lovelace panel if the "lovelace" dashboard was deleted
            if url_path == DOMAIN:
                _async_ensure_default_panel(hass)
            return

        renamed_from: str | None = None

        if change_type == collection.CHANGE_ADDED:
            existing = hass.data[LOVELACE_DATA].dashboards.get(url_path)

            if existing:
                _LOGGER.warning(
                    "Cannot register panel at %s, it is already defined in %s",
                    url_path,
                    existing,
                )
                return

            hass.data[LOVELACE_DATA].dashboards[url_path] = dashboard.LovelaceStorage(
                hass, item
            )

            update = False
        elif item_id not in storage_url_paths:
            # Not registered at startup because its url path was taken; a new
            # url path is free, so register it there now.
            if url_path in hass.data[LOVELACE_DATA].dashboards:
                return
            hass.data[LOVELACE_DATA].dashboards[url_path] = dashboard.LovelaceStorage(
                hass, item
            )
            update = False
        else:
            dashboards = hass.data[LOVELACE_DATA].dashboards
            old_url_path = storage_url_paths[item_id]
            owns_panel = item_id in registered_panels
            update = owns_panel and old_url_path == url_path
            if old_url_path != url_path:
                if owns_panel:
                    renamed_from = old_url_path
                    frontend.async_remove_panel(hass, old_url_path)
                dashboards[url_path] = dashboards.pop(old_url_path)
            dashboards[url_path].config = item

        storage_url_paths[item_id] = url_path

        try:
            _register_panel(hass, url_path, MODE_STORAGE, item, update)
        except ValueError:
            registered_panels.discard(item_id)
            _LOGGER.warning("Failed to %s panel %s from storage", change_type, url_path)
            return
        registered_panels.add(item_id)

        # Only after the rename is complete, as this waits for storage.
        if renamed_from is not None:
            async with default_panel_lock:
                await _async_update_default_panel(hass, renamed_from, url_path)

    # Process YAML dashboards
    for url_path, dashboard_conf in hass.data[LOVELACE_DATA].yaml_dashboards.items():
        # For now always mode=yaml
        lovelace_config = dashboard.LovelaceYAML(hass, url_path, dashboard_conf)
        hass.data[LOVELACE_DATA].dashboards[url_path] = lovelace_config

        try:
            _register_panel(hass, url_path, MODE_YAML, dashboard_conf, False)
        except ValueError:
            _LOGGER.warning("Panel url path %s is not unique", url_path)

    # Process storage dashboards
    dashboards_collection = dashboard.DashboardsCollection(hass)
    hass.data[LOVELACE_DATA].dashboards_collection = dashboards_collection

    dashboards_collection.async_add_listener(storage_dashboard_changed)
    await dashboards_collection.async_load()

    # A YAML dashboard at the default url_path replaces the default storage dashboard
    if DOMAIN not in hass.data[LOVELACE_DATA].yaml_dashboards:
        await _async_migrate_default_config(hass, dashboards_collection)

    # Ensure lovelace panel is always registered for backwards compatibility
    _async_ensure_default_panel(hass)

    dashboard.DashboardsCollectionWebSocket(
        dashboards_collection,
        "lovelace/dashboards",
        "dashboard",
        STORAGE_DASHBOARD_CREATE_FIELDS,
        STORAGE_DASHBOARD_UPDATE_FIELDS,
    ).async_setup(hass)

    def create_map_dashboard() -> None:
        """Create a map dashboard."""
        hass.async_create_task(_create_map_dashboard(hass, dashboards_collection))

    if not onboarding.async_is_onboarded(hass):
        onboarding.async_add_listener(hass, create_map_dashboard)

    return True


@callback
def _async_ensure_default_panel(hass: HomeAssistant) -> None:
    """Ensure a default lovelace panel is registered for backward compatibility."""
    if not frontend.async_panel_exists(hass, DOMAIN):
        frontend.async_register_built_in_panel(hass, DOMAIN)


async def _async_update_default_panel(
    hass: HomeAssistant, old_url_path: str, url_path: str
) -> None:
    """Point default panels to the new url path of a renamed dashboard."""

    async def move(
        store_load: Awaitable[frontend.SystemStore | frontend.UserStore],
    ) -> None:
        try:
            store = await store_load
            core_data = store.data.get("core")
            # User data is free-form, so "core" isn't always a dict.
            if (
                isinstance(core_data, dict)
                and core_data.get("default_panel") == old_url_path
            ):
                await store.async_set_item(
                    "core", {**core_data, "default_panel": url_path}
                )
        except HomeAssistantError as err:
            # The dashboard already moved, and the other stores still need updating.
            _LOGGER.error("Failed to update the default panel: %s", err)

    await move(frontend.async_system_store(hass))
    # A user's own default panel goes before the system one.
    for user in await hass.auth.async_get_users():
        if not user.system_generated:
            await move(frontend.async_user_store(hass, user.id))


@callback
def _register_panel(
    hass: HomeAssistant, url_path: str | None, mode: str, config: dict, update: bool
) -> None:
    """Register a panel."""
    kwargs = {
        "frontend_url_path": url_path,
        "require_admin": config[CONF_REQUIRE_ADMIN],
        "show_in_sidebar": config[CONF_SHOW_IN_SIDEBAR],
        "sidebar_title": config[CONF_TITLE],
        "sidebar_icon": config.get(CONF_ICON, DEFAULT_ICON),
        "config": {"mode": mode},
        "update": update,
    }

    frontend.async_register_built_in_panel(hass, DOMAIN, **kwargs)


async def _create_map_dashboard(
    hass: HomeAssistant, dashboards_collection: dashboard.DashboardsCollection
) -> None:
    """Create a map dashboard."""
    translations = await async_get_translations(
        hass, hass.config.language, "dashboard", {onboarding.DOMAIN}
    )
    title = translations["component.onboarding.dashboard.map.title"]

    await dashboards_collection.async_create_item(
        {
            CONF_ALLOW_SINGLE_WORD: True,
            CONF_ICON: "mdi:map",
            CONF_TITLE: title,
            CONF_URL_PATH: "map",
        }
    )

    map_store = hass.data[LOVELACE_DATA].dashboards["map"]
    await map_store.async_save({"strategy": {"type": "map"}})


async def _async_migrate_default_config(
    hass: HomeAssistant, dashboards_collection: dashboard.DashboardsCollection
) -> None:
    """Migrate default lovelace storage config to a named dashboard entry.

    This migration:
    1. Skips if a dashboard with url_path "lovelace" already exists
    2. Skips if .storage/lovelace has no data
    3. Creates a new dashboard entry with url_path "lovelace"
    4. Handles storage files:
       a. If .storage/lovelace.lovelace does not exist, copies data and removes old file
       b. If .storage/lovelace.lovelace already exists,
          renames old file to lovelace_old as backup
    5. Sets the default panel to "lovelace" if not already configured
    """
    # 1. Skip if already migrated (dashboard with url_path "lovelace" exists)
    for item in dashboards_collection.async_items():
        if item.get(CONF_URL_PATH) == DOMAIN:
            return

    # 2. Skip if old storage data does not exist
    old_store = Store[dict[str, Any]](
        hass,
        dashboard.CONFIG_STORAGE_VERSION,
        dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        owner=DOMAIN,
    )
    old_data = await old_store.async_load()
    if old_data is None or old_data.get("config") is None:
        return

    _LOGGER.info("Migrating default lovelace config to dashboard entry")

    # 3. Create dashboard entry
    translations = await async_get_translations(
        hass, hass.config.language, "dashboard", {onboarding.DOMAIN}
    )
    title = translations.get(
        "component.onboarding.dashboard.overview.title", "Overview"
    )

    try:
        await dashboards_collection.async_create_item(
            {
                CONF_ALLOW_SINGLE_WORD: True,
                CONF_ICON: DEFAULT_ICON,
                CONF_TITLE: title,
                CONF_URL_PATH: DOMAIN,
            }
        )
    except HomeAssistantError, probatio.Invalid:
        _LOGGER.exception("Failed to create dashboard entry during migration")
        return

    # 4. Handle storage files
    new_store = Store[dict[str, Any]](
        hass,
        dashboard.CONFIG_STORAGE_VERSION,
        dashboard.CONFIG_STORAGE_KEY.format(DOMAIN),
        owner=DOMAIN,
    )
    if await new_store.async_load() is None:
        await new_store.async_save(old_data)
        await old_store.async_remove()
    else:
        # This should not happen because "lovelace" was a forbidden dashboard
        # url_path before this migration existed. Rename old file as backup
        # to avoid data loss just in case.
        with suppress(FileNotFoundError):
            await hass.async_add_executor_job(
                os.rename,
                old_store.path,
                old_store.path + "_old",
            )

    _LOGGER.info("Successfully migrated default lovelace config to dashboard entry")

    # 5. Set default panel to lovelace if not already configured
    system_store = await frontend.async_system_store(hass)
    core_data = system_store.data.get("core")
    if core_data is None or core_data.get("default_panel") is None:
        await system_store.async_set_item(
            "core", {**(core_data or {}), "default_panel": DOMAIN}
        )
        _LOGGER.info("Set default panel to 'lovelace' during migration")


__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
