"""LLM tools for the recorder integration."""

import asyncio
from fnmatch import fnmatchcase
from typing import override

import probatio
from sqlalchemy.exc import SQLAlchemyError

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.helpers.recorder import get_instance
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import DOMAIN
from .core import Recorder
from .database_usage import DATA_DATABASE_USAGE, DatabaseUsage
from .entity_options import is_entity_recorded

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 500


def _sum(values: list[int | None]) -> int | None:
    """Return the sum of byte figures, or None when the engine has none."""
    if None in values:
        return None
    return sum(value for value in values if value is not None)


def _matches(item_id: str | None, patterns: list[str] | None) -> bool:
    """Return if an ID matches one of the patterns, or if there are none."""
    if patterns is None:
        return True
    return item_id is not None and any(
        fnmatchcase(item_id, pattern.strip().lower()) for pattern in patterns
    )


def _largest(
    items: list[tuple[int | None, int, JsonObjectType]], limit: int
) -> JsonObjectType:
    """Return the items with the most bytes, then rows, first, with their sums.

    Each item is its bytes, its rows and what the result shows of it.
    """
    items.sort(key=lambda item: (item[0] or 0, item[1]), reverse=True)
    result: JsonObjectType = {
        "count": len(items),
        "rows": sum(rows for _, rows, _ in items),
        "bytes": _sum([size for size, _, _ in items]),
        "items": list[JsonValueType](item for _, _, item in items[:limit]),
    }
    if len(items) > limit:
        result["truncated"] = True
    return result


def _format_usage(
    hass: HomeAssistant,
    instance: Recorder,
    usage: DatabaseUsage,
    patterns: list[str] | None,
    include_statistics: bool,
    limit: int,
) -> JsonObjectType:
    """Return the part of the usage report the arguments ask for."""
    result: JsonObjectType = {
        # The YAML options of the recorder, without db_url as it can hold a password
        "settings": {
            "database": instance.dialect_name,
            "purge_keep_days": instance.keep_days,
            "auto_purge": instance.auto_purge,
            "auto_repack": instance.auto_repack,
            "commit_interval": instance.commit_interval,
        },
        "generated_at": usage["generated_at"].isoformat(),
        "total_bytes": usage["total_bytes"],
        "free_bytes": usage["free_bytes"],
        "wal_bytes": usage["wal_bytes"],
        "tables": None
        if usage["tables"] is None
        else list[JsonValueType](
            {"table": table["table"], "bytes": table["bytes"]}
            for table in sorted(
                usage["tables"], key=lambda table: table["bytes"], reverse=True
            )
        ),
    }
    entities: list[tuple[int | None, int, JsonObjectType]] = []
    for entity in usage["entities"]:
        if not _matches(entity["entity_id"], patterns):
            continue
        size = _sum([entity["states_bytes"], entity["attributes_bytes"]])
        entities.append(
            (
                size,
                entity["states"],
                {
                    "entity_id": entity["entity_id"],
                    "recorded": None
                    if entity["entity_id"] is None
                    else is_entity_recorded(hass, entity["entity_id"]),
                    "states": entity["states"],
                    "bytes": size,
                    "states_bytes": entity["states_bytes"],
                    "attributes_bytes": entity["attributes_bytes"],
                },
            )
        )
    result["entities"] = _largest(entities, limit)
    if not include_statistics:
        return result
    statistics: list[tuple[int | None, int, JsonObjectType]] = []
    for statistic in usage["statistics"]:
        if not _matches(statistic["statistic_id"], patterns):
            continue
        size = _sum(
            [statistic["statistics_bytes"], statistic["statistics_short_term_bytes"]]
        )
        rows = statistic["statistics"] + statistic["statistics_short_term"]
        statistics.append(
            (
                size,
                rows,
                {
                    "statistic_id": statistic["statistic_id"],
                    "source": statistic["source"],
                    "statistics": statistic["statistics"],
                    "statistics_short_term": statistic["statistics_short_term"],
                    "bytes": size,
                },
            )
        )
    result["statistics"] = _largest(statistics, limit)
    return result


class GetDatabaseUsageTool(Tool):
    """LLM Tool to report which entities and statistics use database space."""

    name = "recorder__get_database_usage"
    title = "Get database usage"
    description = (
        "Report the space the recorder database uses: its size, the size of each "
        "table, and the rows and estimated bytes of each entity and statistic, the "
        "largest first. Use this to answer which entities fill the database, or how "
        "much a group of entities uses, and to suggest recorder settings that save "
        "space. 'settings' gives the recorder options, which are set in YAML. It "
        "does not give the include and exclude filters: a suggested filter must "
        "keep the ones the user has. 'recorded' tells if these filters let the "
        "recorder record an entity, not if it records now. Rows of entities that "
        "are no longer recorded stay until they are purged. 'count', 'rows' and "
        "'bytes' of 'entities' "
        "and 'statistics' sum all matching items, also those left out by the limit. "
        "An entity_id or statistic_id of null holds rows without a known ID. Byte "
        "figures are estimates, approximate on MySQL and MariaDB, and null when the "
        "database cannot report table sizes. The tool uses the last report, which "
        "can be up to an hour old: 'generated_at' gives its time. Without a report, "
        "it analyzes the database, which can take minutes on a large database."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "entity_id",
                description=(
                    "Only report entities and statistics with IDs that match one of "
                    "these patterns. '*' matches any text, like 'device_tracker.*' "
                    "or 'sensor.*_power'."
                ),
            ): probatio.All(
                probatio.EnsureList(),
                [str],
                probatio.Length(min=1),
            ),
            probatio.Optional(
                "include_statistics",
                description="Also report the long-term and short-term statistics.",
                default=False,
            ): cv.boolean,
            probatio.Optional(
                "limit",
                description="The largest entities and statistics to list.",
                default=_DEFAULT_LIMIT,
            ): probatio.All(int, probatio.Range(min=1, max=_MAX_LIMIT)),
            probatio.Optional(
                "refresh",
                description=(
                    "Analyze the database again instead of using the last report, "
                    "unless that report is less than a minute old. This can take "
                    "minutes on a large database. Only use it when the user asks "
                    "for current figures."
                ),
                default=False,
            ): cv.boolean,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the database usage report."""
        args = self.parameters(tool_input.tool_args)
        cache = hass.data[DATA_DATABASE_USAGE]
        instance = get_instance(hass)
        usage = None if args["refresh"] else cache.usage
        if usage is None:
            # Shielded, as cancelling these shared futures would break recorder startup
            if (
                await asyncio.shield(instance.async_db_connected)
                and instance.migration_in_progress
            ):
                raise HomeAssistantError("The recorder database is being migrated.")
            if not await asyncio.shield(instance.async_db_ready):
                raise HomeAssistantError("The recorder database is not available.")
            try:
                usage = await cache.async_refresh(instance)
            except SQLAlchemyError as err:
                raise HomeAssistantError(
                    "The recorder database could not be analyzed."
                ) from err
        return ToolResult(
            data=_format_usage(
                hass,
                instance,
                usage,
                args.get("entity_id"),
                args["include_statistics"],
                args["limit"],
            )
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the recorder LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetDatabaseUsageTool()])
