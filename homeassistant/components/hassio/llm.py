"""LLM tools for the Hass.io integration."""

import asyncio
from datetime import UTC, datetime, timedelta
import math
from typing import override

from aiohasupervisor import ResponseLineIterator, SupervisorClient, SupervisorError
from aiohasupervisor.models import (
    AddonsStats,
    AddonState,
    HomeAssistantStats,
    LogFormat,
    LogsOptions,
    Plugin,
    SupervisorStats,
)

from homeassistant.components.llm import LLMTools
from homeassistant.components.system_log.llm import SystemLogGetLogsTool  # pylint: disable=home-assistant-component-root-import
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

from .const import DATA_ADDONS_LIST, DOMAIN
from .handler import get_supervisor_client

APP_SOURCE_PREFIX = "app:"

# Core and Supervisor lines start with their own timestamp and level
_PLAIN_SOURCES = ["core", "supervisor"]
_SYSTEM_SOURCES = {
    "core": "Home Assistant",
    "supervisor": "the Supervisor",
    "host": "the operating system, records have no level",
    "dns": "the DNS plugin, records have no level",
    "audio": "the audio plugin, records have no level",
    "multicast": "the multicast plugin, records have no level",
}


def _journal_time(time: datetime) -> str:
    """Return the time in seconds with microseconds for the journal.

    The exact time lets the next page start within a second that has more
    lines than one read.
    """
    microseconds = (time - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(
        microseconds=1
    )
    return f"{microseconds // 1_000_000}.{microseconds % 1_000_000:06d}"


class SupervisorGetAppsTool(Tool):
    """LLM tool listing installed apps from the Supervisor."""

    name = "hassio__get_apps"
    title = "Get installed apps"
    description = (
        "List installed Home Assistant apps (formerly add-ons), including their "
        "names, slugs, installed and latest available versions, update availability, "
        "and running state. Use this to check which version of an app is installed "
        "or whether it is running. To read an app's logs, use hassio__get_logs "
        "with source app:<slug>."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the currently installed apps and their versions."""
        supervisor = get_supervisor_client(hass)
        try:
            apps = await supervisor.addons.list()
        except SupervisorError as err:
            raise HomeAssistantError("Could not list installed apps") from err

        return ToolResult(
            data={
                "apps": [
                    {
                        "name": app.name,
                        "slug": app.slug,
                        "installed_version": app.version,
                        "latest_version": app.version_latest,
                        "update_available": app.update_available,
                        "state": app.state.value,
                    }
                    for app in sorted(
                        apps, key=lambda app: (app.name.casefold(), app.slug)
                    )
                ]
            }
        )


async def _async_get_app_stats(
    supervisor: SupervisorClient, slug: str
) -> AddonsStats | None:
    """Return the statistics of an app, or None when they cannot be read."""
    try:
        return await supervisor.addons.addon_stats(slug)
    except SupervisorError:
        return None


def _container(
    kind: str,
    name: str,
    slug: str | None,
    stats: AddonsStats | HomeAssistantStats | SupervisorStats,
) -> JsonObjectType:
    """Return the resource usage of a container."""
    return {
        "kind": kind,
        "name": name,
        "slug": slug,
        "cpu_percent": stats.cpu_percent,
        "memory_used_mb": round(stats.memory_usage / 1024**2, 1),
        "memory_limit_mb": round(stats.memory_limit / 1024**2, 1),
        "memory_used_percent": stats.memory_percent,
    }


class SupervisorGetResourceUsageTool(Tool):
    """LLM tool returning the resource usage of the containers and the host disk."""

    name = "hassio__get_resource_usage"
    title = "Get resource usage"
    description = (
        "Get the processor and memory use of Home Assistant Core, the "
        "Supervisor and each started app, and the use of the data disk. Use "
        "this to find what uses the processor or the memory, or to check "
        "the disk space. For the processor and memory use of the whole "
        "system, use hardware__get_system_status. 'kind' is 'core', "
        "'supervisor' or 'app', and 'slug' is null unless it is an app. "
        "'memory_used_percent' is the share of 'memory_limit_mb', the "
        "memory that the container is allowed to use. Apps that do not "
        "run are not listed, and neither is an app whose values cannot be "
        "read. 'life_time_percent' is the used share of the expected life "
        "of the disk, and null when the disk does not report it."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the resource usage of the containers and the host disk."""
        supervisor = get_supervisor_client(hass)
        try:
            host, core_stats, supervisor_stats, apps = await asyncio.gather(
                supervisor.host.info(),
                supervisor.homeassistant.stats(),
                supervisor.supervisor.stats(),
                supervisor.addons.list(),
            )
        except SupervisorError as err:
            raise HomeAssistantError("Could not read the resource usage") from err

        started_apps = sorted(
            (
                app
                for app in apps
                if app.state in {AddonState.STARTED, AddonState.STARTUP}
            ),
            key=lambda app: (app.name.casefold(), app.slug),
        )
        apps_stats = await asyncio.gather(
            *(_async_get_app_stats(supervisor, app.slug) for app in started_apps)
        )
        containers: list[JsonValueType] = [
            _container("core", "Home Assistant Core", None, core_stats),
            _container("supervisor", "Supervisor", None, supervisor_stats),
            *(
                _container("app", app.name, app.slug, stats)
                for app, stats in zip(started_apps, apps_stats, strict=True)
                if stats is not None
            ),
        ]

        return ToolResult(
            data={
                "disk": {
                    "total_gb": host.disk_total,
                    "used_gb": host.disk_used,
                    "free_gb": host.disk_free,
                    "life_time_percent": host.disk_life_time,
                },
                "containers": containers,
            }
        )


class SupervisorGetLogsTool(SystemLogGetLogsTool):
    """LLM Tool querying the logs of the system and apps from the Supervisor."""

    name = "hassio__get_logs"
    integration = DOMAIN

    def __init__(self, apps: dict[str, str]) -> None:
        """Initialize the tool with the names of the installed apps by slug."""
        super().__init__(
            {
                **_SYSTEM_SOURCES,
                **{
                    f"{APP_SOURCE_PREFIX}{slug}": (
                        f"the {name} app, records have no level"
                    )
                    for slug, name in apps.items()
                },
            },
            _PLAIN_SOURCES,
        )

    @override
    async def async_read_source(
        self,
        hass: HomeAssistant,
        source: str,
        start_time: datetime,
        end_time: datetime,
        lines: int,
        newest: bool,
    ) -> list[str]:
        """Return the oldest or newest lines of a source in the time window."""
        options = LogsOptions(
            # Verbose adds the timestamp and the process to each line
            format=LogFormat.PLAIN if source in _PLAIN_SOURCES else LogFormat.VERBOSE,
            no_colors=True,
            # The journal has lines received after the record was created,
            # so read until a later time and filter the rest out later
            range=(
                # With a start, the journal reads forward from it, so the
                # lines before the start are also filtered out later
                f"realtime=:{_journal_time(end_time + timedelta(seconds=1))}"
                f":-{lines - 1}:{lines}"
                if newest
                else (
                    f"realtime={_journal_time(start_time)}"
                    f":{math.floor(end_time.timestamp()) + 1}:{lines}"
                )
            ),
        )
        try:
            stream = await _async_open_log(hass, source, options)
            return [line async for line in stream]
        except SupervisorError as err:
            raise HomeAssistantError(f"Could not read the {source} log") from err


async def _async_open_log(
    hass: HomeAssistant, source: str, options: LogsOptions
) -> ResponseLineIterator:
    """Open the log of a source."""
    client = get_supervisor_client(hass)
    if source.startswith(APP_SOURCE_PREFIX):
        return await client.addons.addon_logs(
            source.removeprefix(APP_SOURCE_PREFIX), options
        )
    match source:
        case "core":
            return await client.homeassistant.logs(options)
        case "supervisor":
            return await client.supervisor.logs(options)
        case "host":
            return await client.host.logs(options)
    return await client.plugins.logs(Plugin(source), options)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the Hass.io LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    apps = {app.slug: app.name for app in hass.data.get(DATA_ADDONS_LIST) or []}
    return LLMTools(
        tools=[
            SupervisorGetLogsTool(apps),
            SupervisorGetAppsTool(),
            SupervisorGetResourceUsageTool(),
        ]
    )
