"""LLM tools for the recorder integration."""

import asyncio
from datetime import datetime
from fnmatch import fnmatchcase
from functools import partial
import math
from typing import override

import probatio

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
    parse_datetime_as_utc,
)
from homeassistant.helpers.recorder import get_instance
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import DOMAIN
from .core import Recorder
from .database_usage import DATA_DATABASE_USAGE, DatabaseUsage
from .entity_options import is_entity_recorded
from .models import StatisticMetaData
from .statistics import (
    STATISTIC_UNIT_TO_UNIT_CONVERTER,
    UNIT_CLASS_TO_UNIT_CONVERTER,
    async_change_statistics_unit,
    async_update_statistics_metadata,
    can_convert_units,
    get_metadata,
    validate_statistics,
)
from .tasks import SynchronizeTask

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 500
_TASK_TIMEOUT = 10
_UNIT_CLASSES = sorted(
    unit_class for unit_class in UNIT_CLASS_TO_UNIT_CONVERTER if unit_class
)
_STATISTIC_ID_DESCRIPTION = (
    "An entity ID, like 'sensor.energy', or the ID of a statistic without an "
    "entity, like 'opower:electricity'. history__search_statistics finds them."
)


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
        "space. 'settings' gives the recorder options, which are set in YAML. "
        "'recorded' is false for entities the recorder no longer records: their "
        "rows stay until they are purged. 'count', 'rows' and 'bytes' of 'entities' "
        "and 'statistics' sum all matching items, also those left out by the limit. "
        "An entity_id or statistic_id of null holds rows without a known ID. Byte "
        "figures are estimates, approximate on MySQL and MariaDB, and null when the "
        "database cannot report table sizes. The report can be up to an hour old: "
        "'generated_at' gives its time."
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
                    "Analyze the database again instead of using the last report. "
                    "This can take minutes on a large database. Only use it when "
                    "the user asks for current figures."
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
            usage = await cache.async_refresh(instance)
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


async def _async_get_metadata(
    hass: HomeAssistant, statistic_ids: list[str]
) -> dict[str, StatisticMetaData]:
    """Return the metadata of the statistics, or raise when one has none."""
    metadata = await get_instance(hass).async_add_executor_job(
        partial(get_metadata, hass, statistic_ids=set(statistic_ids))
    )
    if missing := [
        statistic_id for statistic_id in statistic_ids if statistic_id not in metadata
    ]:
        raise HomeAssistantError(
            f"No statistics are recorded for: {', '.join(missing)}"
        )
    return {statistic_id: meta for statistic_id, (_, meta) in metadata.items()}


def _parse_time(args: dict[str, str], key: str) -> datetime:
    """Return a time argument in UTC."""
    if (value := parse_datetime_as_utc(args[key])) is None:
        raise HomeAssistantError(f"Invalid {key}")
    return value


async def _async_result(hass: HomeAssistant, data: JsonObjectType) -> ToolResult:
    """Return the result after the recorder has done the queued change."""
    # The recorder runs its tasks in order, so this task runs after the change
    future: asyncio.Future[None] = hass.loop.create_future()
    get_instance(hass).queue_task(SynchronizeTask(future))
    try:
        async with asyncio.timeout(_TASK_TIMEOUT):
            await future
    except TimeoutError:
        # Not an error, as a repeated call would make the change twice
        data["pending"] = (
            "The recorder is busy. The change is queued and is applied later. "
            "Do not repeat the call."
        )
    return ToolResult(data=data)


class ValidateStatisticsTool(Tool):
    """LLM Tool to list the problems of the long-term statistics."""

    name = "recorder__validate_statistics"
    title = "Validate statistics"
    description = (
        "List the problems of the long-term statistics of sensors. Each issue has a "
        "statistic_id and a type. 'units_changed': the sensor now has the unit "
        "state_unit, which cannot be converted to metadata_unit, the unit of the "
        "stored statistics, so no new statistics are stored. Fix the unit of the "
        "sensor, or use recorder__change_statistics_unit. 'mean_type_changed': the "
        "sensor now needs another kind of mean, and the stored statistics do not "
        "fit it. 'state_class_removed': the sensor has no state class anymore, so "
        "no new statistics are stored. 'entity_not_recorded' and "
        "'entity_no_longer_recorded': the recorder settings leave out the sensor. "
        "'no_state': the statistics have no sensor anymore, for example after the "
        "sensor was removed. recorder__clear_statistics deletes statistics that "
        "are not needed anymore."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema({})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the problems of the statistics."""
        validation = await get_instance(hass).async_add_executor_job(
            validate_statistics, hass
        )
        issues: list[JsonValueType] = [
            {**(issue.data or {}), "statistic_id": statistic_id, "type": issue.type}
            for statistic_id, statistic_issues in sorted(validation.items())
            for issue in statistic_issues
        ]
        return ToolResult(data={"issues": issues})


class AdjustStatisticsSumTool(Tool):
    """LLM Tool to correct a wrong value in the long-term statistics of a meter."""

    name = "recorder__adjust_statistics_sum"
    title = "Adjust statistics sum"
    description = (
        "Correct a wrong value in the long-term statistics of a meter, for example "
        "a spike in the energy dashboard. Only statistics with has_sum can be "
        "adjusted. The adjustment is added to the change of the hour that holds "
        "start_time: to turn a wrong change of 500 into the correct 2, use the "
        "adjustment -498. The changes of the later hours stay the same. First "
        "find the wrong hour and its change with history__get_history and the "
        "period 'hour'. This cannot be undone, and each call adds the adjustment "
        "again. Tell the user the hour and the old and new value, and only call "
        "this after the user confirms."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=False, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "statistic_id", description=_STATISTIC_ID_DESCRIPTION
            ): str,
            probatio.Required(
                "start_time",
                description=(
                    "Start of the hour with the wrong change as an ISO 8601 "
                    "datetime. Local time is used when no UTC offset is given."
                ),
            ): str,
            probatio.Required(
                "adjustment",
                description="The value to add to the change. It can be negative.",
            ): probatio.Coerce(float),
            probatio.Required(
                "adjustment_unit",
                description=(
                    "The unit of the adjustment: the 'unit' that "
                    "history__get_history gives for the statistic, like 'kWh'. "
                    "An empty string means no unit."
                ),
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Adjust the sum of a statistic."""
        args = self.parameters(tool_input.tool_args)
        statistic_id: str = args["statistic_id"]
        # The recorder only adjusts the periods that start at or after this time
        start_time = _parse_time(args, "start_time").replace(
            minute=0, second=0, microsecond=0
        )
        if not math.isfinite(args["adjustment"]):
            raise HomeAssistantError("The adjustment must be a finite number.")
        metadata = (await _async_get_metadata(hass, [statistic_id]))[statistic_id]
        if not metadata["has_sum"]:
            raise HomeAssistantError(f"The statistic '{statistic_id}' has no sum.")
        unit = metadata["unit_of_measurement"]
        # A statistic without a unit stores it as None or as an empty string
        adjustment_unit: str | None = args["adjustment_unit"] or (
            None if unit else unit
        )
        if adjustment_unit != unit and not can_convert_units(
            metadata["unit_class"], adjustment_unit, unit
        ):
            raise HomeAssistantError(f"Cannot convert {adjustment_unit} to {unit}.")

        get_instance(hass).async_adjust_statistics(
            statistic_id, start_time, args["adjustment"], adjustment_unit
        )
        return await _async_result(
            hass,
            {
                "statistic_id": statistic_id,
                "start_time": dt_util.as_local(start_time).isoformat(),
                "adjustment": args["adjustment"],
                "adjustment_unit": adjustment_unit,
            },
        )


class ClearStatisticsTool(Tool):
    """LLM Tool to delete long-term statistics."""

    name = "recorder__clear_statistics"
    title = "Clear statistics"
    description = (
        "Delete the long-term and short-term statistics of one or more statistic "
        "IDs. Without a time span, this deletes all statistics of each ID. With "
        "start_time and end_time, it only deletes the periods that overlap the "
        "time span, also the ones that overlap it in part. This does not delete "
        "the entity, which gets new statistics when it still has a state class. "
        "This cannot be undone. Tell the user what will be deleted, and only "
        "call this after the user confirms."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "statistic_ids",
                description=(
                    "Entity IDs, like 'sensor.energy', or the IDs of statistics "
                    "without an entity, like 'opower:electricity'."
                ),
            ): probatio.All([str], probatio.Length(min=1)),
            probatio.Optional(
                "start_time",
                description=(
                    "Start of the time span to delete as an ISO 8601 datetime. "
                    "Local time is used when no UTC offset is given. Needs end_time."
                ),
            ): str,
            probatio.Optional(
                "end_time",
                description=(
                    "End of the time span to delete as an ISO 8601 datetime. "
                    "Local time is used when no UTC offset is given. Needs "
                    "start_time."
                ),
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Delete statistics."""
        args = self.parameters(tool_input.tool_args)
        statistic_ids: list[str] = args["statistic_ids"]
        if ("start_time" in args) != ("end_time" in args):
            raise HomeAssistantError("Give both start_time and end_time, or none.")
        start_time: datetime | None = None
        end_time: datetime | None = None
        if "start_time" in args:
            start_time = _parse_time(args, "start_time")
            end_time = _parse_time(args, "end_time")
            if start_time >= end_time:
                raise HomeAssistantError("start_time must be before end_time")
        await _async_get_metadata(hass, statistic_ids)

        get_instance(hass).async_clear_statistics(
            statistic_ids, start_time=start_time, end_time=end_time
        )
        return await _async_result(
            hass, {"cleared": list[JsonValueType](statistic_ids)}
        )


class ChangeStatisticsUnitTool(Tool):
    """LLM Tool to change the unit of long-term statistics."""

    name = "recorder__change_statistics_unit"
    title = "Change statistics unit"
    description = (
        "Change the unit of the stored long-term statistics of one statistic ID. "
        "With convert true, the stored values are converted to the new unit, like "
        "Wh to kWh. This only works for the statistics of an entity, and for "
        "units that can be converted. With convert false, only the unit changes "
        "and the values stay the same. Use this when the values were stored with "
        "the wrong unit, or to fix a 'units_changed' issue of "
        "recorder__validate_statistics when the old values are correct in the "
        "new unit. This cannot be undone. Tell the user the old and the new "
        "unit, and only call this after the user confirms."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "statistic_id", description=_STATISTIC_ID_DESCRIPTION
            ): str,
            probatio.Required(
                "unit_of_measurement",
                description="The new unit. An empty string means no unit.",
            ): str,
            probatio.Required(
                "convert",
                description="Convert the stored values to the new unit.",
            ): cv.boolean,
            probatio.Optional(
                "unit_class",
                description=(
                    "Only without convert: the unit class of the new unit, which "
                    "sets the units it can be converted to. Use state_unit_class "
                    "of the 'units_changed' issue (default: picked from the unit)."
                ),
            ): probatio.In(_UNIT_CLASSES),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Change the unit of a statistic."""
        args = self.parameters(tool_input.tool_args)
        statistic_id: str = args["statistic_id"]
        new_unit: str | None = args["unit_of_measurement"] or None
        metadata = (await _async_get_metadata(hass, [statistic_id]))[statistic_id]
        old_unit = metadata["unit_of_measurement"]
        if new_unit == old_unit:
            raise HomeAssistantError(f"The unit is already {old_unit}.")

        if args["convert"]:
            if metadata["source"] != DOMAIN:
                raise HomeAssistantError(
                    "Only the statistics of an entity can be converted."
                )
            if new_unit is None or old_unit is None:
                raise HomeAssistantError(f"Cannot convert {old_unit} to {new_unit}.")
            await async_change_statistics_unit(
                hass,
                statistic_id,
                new_unit_of_measurement=new_unit,
                old_unit_of_measurement=old_unit,
            )
        else:
            unit_class: str | None = args.get("unit_class")
            if (
                unit_class is None
                and (converter := STATISTIC_UNIT_TO_UNIT_CONVERTER.get(new_unit))
                is not None
            ):
                unit_class = converter.UNIT_CLASS
            async_update_statistics_metadata(
                hass,
                statistic_id,
                new_unit_class=unit_class,
                new_unit_of_measurement=new_unit,
            )
        return await _async_result(
            hass,
            {
                "statistic_id": statistic_id,
                "old_unit_of_measurement": old_unit,
                "unit_of_measurement": new_unit,
                "converted": args["convert"],
            },
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the recorder LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[
            GetDatabaseUsageTool(),
            ValidateStatisticsTool(),
            AdjustStatisticsSumTool(),
            ClearStatisticsTool(),
            ChangeStatisticsUnitTool(),
        ]
    )
