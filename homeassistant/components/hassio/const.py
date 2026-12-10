"""Hass.io const variables."""

from datetime import timedelta
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from aiohasupervisor.models import (
        AddonsStats,
        HomeAssistantInfo,
        HostInfo,
        InstalledAddon,
        InstalledAddonComplete,
        NetworkInfo,
        OSInfo,
        RootInfo,
        StoreInfo,
        SupervisorInfo,
    )

    from .auto_update import AutoUpdateManager
    from .coordinator import (
        HassioAddOnDataUpdateCoordinator,
        HassioMainDataUpdateCoordinator,
        HassioStatsDataUpdateCoordinator,
        SupervisorIssuesCoordinator,
        SupervisorJobsCoordinator,
    )


DOMAIN = "hassio"

ATTR_ADDON = "addon"
ATTR_ADDONS = "addons"
ATTR_ADMIN = "admin"
ATTR_CONFIG = "config"
ATTR_DATA = "data"
ATTR_SESSION = "session"
ATTR_SESSION_DATA_USER_ID = "user_id"
ATTR_DISCOVERY = "discovery"
ATTR_ENABLE = "enable"
ATTR_ENDPOINT = "endpoint"
ATTR_HEALTHY = "healthy"
ATTR_ISSUES = "issues"
ATTR_MESSAGE = "message"
ATTR_METHOD = "method"
ATTR_PANELS = "panels"
ATTR_PARAMS = "params"
ATTR_PASSWORD = "password"
ATTR_RESULT = "result"
ATTR_STARTUP = "startup"
ATTR_SUGGESTIONS = "suggestions"
ATTR_SUPPORTED = "supported"
ATTR_TIMEOUT = "timeout"
ATTR_TITLE = "title"
ATTR_UNHEALTHY = "unhealthy"
ATTR_UNHEALTHY_REASONS = "unhealthy_reasons"
ATTR_UNSUPPORTED = "unsupported"
ATTR_UNSUPPORTED_REASONS = "unsupported_reasons"
ATTR_UPDATE_KEY = "update_key"
ATTR_USERNAME = "username"
ATTR_UUID = "uuid"
ATTR_WS_EVENT = "event"

X_AUTH_TOKEN = "X-Supervisor-Token"
X_FORWARDED_PREFIX = "X-Forwarded-Prefix"
# Deprecated in favor of X-Forwarded-Prefix, will be removed in Home Assistant 2027.12
X_INGRESS_PATH = "X-Ingress-Path"
X_HASS_SOURCE = "X-Hass-Source"

WS_TYPE = "type"
WS_ID = "id"

WS_TYPE_API = "supervisor/api"
WS_TYPE_EVENT = "supervisor/event"
WS_TYPE_INGRESS_INFO = "supervisor/ingress/info"
WS_TYPE_INGRESS_SESSION = "supervisor/ingress/session"
WS_TYPE_INGRESS_VALIDATE_SESSION = "supervisor/ingress/validate_session"
WS_TYPE_SUBSCRIBE = "supervisor/subscribe"

EVENT_SUPERVISOR_EVENT = "supervisor_event"
EVENT_SUPERVISOR_UPDATE = "supervisor_update"
EVENT_HEALTH_CHANGED = "health_changed"
EVENT_SUPPORTED_CHANGED = "supported_changed"
EVENT_ISSUE_CHANGED = "issue_changed"
EVENT_ISSUE_REMOVED = "issue_removed"
EVENT_JOB = "job"
EVENT_STORE_RELOADED = "store_reloaded"
EVENT_ADDON = "addon"

UPDATE_KEY_SUPERVISOR = "supervisor"
UPDATE_KEY_NETWORK = "network"
STARTUP_COMPLETE = "complete"

MAIN_COORDINATOR: HassKey[HassioMainDataUpdateCoordinator] = HassKey(
    "hassio_main_coordinator"
)
ADDONS_COORDINATOR: HassKey[HassioAddOnDataUpdateCoordinator] = HassKey(
    "hassio_addons_coordinator"
)
STATS_COORDINATOR: HassKey[HassioStatsDataUpdateCoordinator] = HassKey(
    "hassio_stats_coordinator"
)
JOBS_COORDINATOR: HassKey[SupervisorJobsCoordinator] = HassKey(
    "hassio_jobs_coordinator"
)
DATA_AUTO_UPDATE: HassKey[AutoUpdateManager] = HassKey("hassio_auto_update")


DATA_CORE_INFO: HassKey[HomeAssistantInfo] = HassKey("hassio_core_info")
DATA_CORE_STATS = "hassio_core_stats"
DATA_HOST_INFO: HassKey[HostInfo] = HassKey("hassio_host_info")
DATA_STORE: HassKey[StoreInfo] = HassKey("hassio_store")
DATA_INFO: HassKey[RootInfo] = HassKey("hassio_info")
DATA_OS_INFO: HassKey[OSInfo] = HassKey("hassio_os_info")
DATA_NETWORK_INFO: HassKey[NetworkInfo] = HassKey("hassio_network_info")
DATA_SUPERVISOR_INFO: HassKey[SupervisorInfo] = HassKey("hassio_supervisor_info")
DATA_SUPERVISOR_STATS = "hassio_supervisor_stats"
DATA_ADDONS_INFO: HassKey[dict[str, InstalledAddonComplete | None]] = HassKey(
    "hassio_addons_info"
)
DATA_ADDONS_STATS: HassKey[dict[str, AddonsStats | None]] = HassKey(
    "hassio_addons_stats"
)
DATA_ADDONS_LIST: HassKey[list[InstalledAddon]] = HassKey("hassio_addons_list")
HASSIO_MAIN_UPDATE_INTERVAL = timedelta(minutes=5)
HASSIO_ADDON_UPDATE_INTERVAL = timedelta(minutes=15)
HASSIO_STATS_UPDATE_INTERVAL = timedelta(seconds=60)
HASSIO_ISSUES_UPDATE_INTERVAL = timedelta(minutes=30)
SUPERVISOR_JOBS_UPDATE_INTERVAL = timedelta(minutes=15)

ATTR_AUTO_UPDATE = "auto_update"
ATTR_VERSION = "version"
ATTR_VERSION_LATEST = "version_latest"
ATTR_CPU_PERCENT = "cpu_percent"
ATTR_MEMORY_PERCENT = "memory_percent"
ATTR_SLUG = "slug"
ATTR_STARTED = "started"
ATTR_URL = "url"
ATTR_REPOSITORY = "repository"
ATTR_REPOSITORIES = "repositories"

DATA_KEY_ADDONS = "addons"
DATA_KEY_OS = "os"
DATA_KEY_SUPERVISOR = "supervisor"
DATA_KEY_CORE = "core"
DATA_KEY_HOST = "host"
DATA_KEY_SUPERVISOR_ISSUES: HassKey[SupervisorIssuesCoordinator] = HassKey(
    "supervisor_issues"
)
DATA_KEY_MOUNTS = "mounts"

ENTRY_DATA_USER = "user"

ENV_SUPERVISOR = "SUPERVISOR"
ENV_SUPERVISOR_SOCKET = "SUPERVISOR_SOCKET"
ENV_SUPERVISOR_TOKEN = "SUPERVISOR_TOKEN"

OPTION_ADD_ON_BACKUP_BEFORE_UPDATE = "add_on_backup_before_update"
OPTION_ADD_ON_BACKUP_RETAIN_COPIES = "add_on_backup_retain_copies"
OPTION_CORE_BACKUP_BEFORE_UPDATE = "core_backup_before_update"

DEFAULT_UPDATE_OPTIONS = {
    OPTION_ADD_ON_BACKUP_BEFORE_UPDATE: False,
    OPTION_ADD_ON_BACKUP_RETAIN_COPIES: 1,
    OPTION_CORE_BACKUP_BEFORE_UPDATE: False,
}

# Automatic Home Assistant updates. A missing enabled option means the user
# has not made a choice yet.
OPTION_CORE_AUTO_UPDATE = "core_auto_update"
OPTION_CORE_AUTO_UPDATE_DELAY = "core_auto_update_delay"
OPTION_CORE_AUTO_UPDATE_WINDOW_START = "core_auto_update_window_start"
OPTION_CORE_AUTO_UPDATE_WINDOW_END = "core_auto_update_window_end"
OPTION_CORE_AUTO_UPDATE_WEEKDAYS = "core_auto_update_weekdays"

CORE_AUTO_UPDATE_DELAYS = (0, 1, 3, 7, 14)
DEFAULT_CORE_AUTO_UPDATE_DELAY = 3
DEFAULT_CORE_AUTO_UPDATE_WINDOW_START = "03:00:00"
DEFAULT_CORE_AUTO_UPDATE_WINDOW_END = "05:00:00"

PLACEHOLDER_KEY_ADDON = "addon"
PLACEHOLDER_KEY_ADDON_INFO = "addon_info"
PLACEHOLDER_KEY_ADDON_DOCUMENTATION = "addon_documentation"
PLACEHOLDER_KEY_ADDON_URL = "addon_url"
PLACEHOLDER_KEY_REFERENCE = "reference"
PLACEHOLDER_KEY_COMPONENTS = "components"
PLACEHOLDER_KEY_FREE_SPACE = "free_space"
PLACEHOLDER_KEY_PORT = "port"
PLACEHOLDER_KEY_REASON = "reason"

ISSUE_KEY_ADDON_APP_PORT_CONFLICT = "issue_addon_app_port_conflict"
ISSUE_KEY_ADDON_BOOT_FAIL = "issue_addon_boot_fail"
ISSUE_KEY_SYSTEM_DOCKER_CONFIG = "issue_system_docker_config"
ISSUE_KEY_ADDON_DETACHED_ADDON_MISSING = "issue_addon_detached_addon_missing"
ISSUE_KEY_ADDON_DETACHED_ADDON_REMOVED = "issue_addon_detached_addon_removed"
ISSUE_KEY_ADDON_PWNED = "issue_addon_pwned"
ISSUE_KEY_CORE_DEPRECATED_TCP_API_REQUEST = "issue_core_deprecated_tcp_api_request"
ISSUE_KEY_SYSTEM_FREE_SPACE = "issue_system_free_space"
ISSUE_KEY_SYSTEM_REBOOT_REQUIRED = "issue_system_reboot_required"
ISSUE_KEY_ADDON_DEPRECATED = "issue_addon_deprecated_addon"
ISSUE_KEY_ADDON_DEPRECATED_ARCH = "issue_addon_deprecated_arch_addon"

ISSUE_MOUNT_MOUNT_FAILED = "issue_mount_mount_failed"

CORE_CONTAINER = "homeassistant"
SUPERVISOR_CONTAINER = "hassio_supervisor"

CONTAINER_STATS = "stats"
REQUEST_REFRESH_DELAY = 10

# Issues offering to uninstall an app, which deletes the app data as well
APP_REMOVE_URLS = {
    "help_url": "https://www.home-assistant.io/help/",
    "community_url": "https://community.home-assistant.io/",
    "backup_url": "/config/backup",
}

EXTRA_PLACEHOLDERS = {
    "issue_mount_mount_failed": {
        "storage_url": "/config/storage",
    },
    ISSUE_KEY_ADDON_DETACHED_ADDON_REMOVED: APP_REMOVE_URLS,
    ISSUE_KEY_SYSTEM_FREE_SPACE: {
        "more_info_free_space": "https://www.home-assistant.io/more-info/free-space",
        "storage_url": "/config/storage",
    },
    ISSUE_KEY_ADDON_PWNED: {
        "more_info_pwned": "https://www.home-assistant.io/more-info/pwned-passwords",
    },
    ISSUE_KEY_ADDON_DEPRECATED: APP_REMOVE_URLS,
    ISSUE_KEY_ADDON_DEPRECATED_ARCH: APP_REMOVE_URLS,
    ISSUE_KEY_CORE_DEPRECATED_TCP_API_REQUEST: {
        "supervisor_token": ENV_SUPERVISOR_TOKEN,
        "command_line_url": "https://www.home-assistant.io/integrations/command_line/",
        "shell_command_url": "https://www.home-assistant.io/integrations/shell_command/",
    },
}

ISSUE_LEARN_MORE_URLS = {
    ISSUE_KEY_CORE_DEPRECATED_TCP_API_REQUEST: "https://www.home-assistant.io/more-info/supervisor-token",
}

ISSUE_BREAKS_IN_HA_VERSION = {
    ISSUE_KEY_CORE_DEPRECATED_TCP_API_REQUEST: "2027.6.0",
}


class SupervisorEntityModel(StrEnum):
    """Supervisor entity model."""

    ADDON = "Home Assistant App"
    OS = "Home Assistant Operating System"
    CORE = "Home Assistant Core"
    SUPERVISOR = "Home Assistant Supervisor"
    HOST = "Home Assistant Host"
    MOUNT = "Home Assistant Mount"


class HassioServiceArgument(StrEnum):
    """Store keys for Supervisor service arguments."""

    ADDON = "addon"
    ADDONS = "addons"
    APP = "app"
    APPS = "apps"
    COMPRESSED = "compressed"
    FOLDERS = "folders"
    HOMEASSISTANT = "homeassistant"
    HOMEASSISTANT_EXCLUDE_DATABASE = "homeassistant_exclude_database"
    INPUT = "input"
    LOCATION = "location"
    NAME = "name"
    PASSWORD = "password"
    SLUG = "slug"


_DEPRECATED_ATTR_FOLDERS = DeprecatedConstantEnum(
    HassioServiceArgument.FOLDERS, "2028.2.0"
)
_DEPRECATED_ATTR_HOMEASSISTANT_EXCLUDE_DATABASE = DeprecatedConstantEnum(
    HassioServiceArgument.HOMEASSISTANT_EXCLUDE_DATABASE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
