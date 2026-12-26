"""LLM tools for the history integration."""

import asyncio
import csv
from datetime import datetime, timedelta
import io
from typing import Any, Literal, override

import probatio
from sqlalchemy import Select, select
from sqlalchemy.engine.row import Row
from sqlalchemy.orm.session import Session

from homeassistant.components.llm import LLMTools
from homeassistant.components.recorder import (
    get_instance,
    is_entity_recorded,
    statistics,
)
from homeassistant.components.recorder.db_schema import (
    SHARED_ATTR_OR_LEGACY_ATTRIBUTES,
    StateAttributes,
    States,
)
from homeassistant.components.recorder.models import (
    StatisticMeanType,
    bytes_to_ulid_or_none,
)
from homeassistant.components.sensor import SensorEntityCapabilityAttribute
from homeassistant.core import HomeAssistant, callback, valid_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    rank_name_match,
)
from homeassistant.helpers.recorder import session_scope
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType, json_loads_object

from .const import DOMAIN

type _Period = Literal["5minute", "hour", "day", "week", "month"]
type _StatisticType = Literal["change", "max", "mean", "min"]

_DEFAULT_TIME_SPAN = timedelta(days=1)
_MAX_ROWS = 500
# The shortest length of each period, used to estimate the number of rows.
_PERIOD_LENGTH: dict[_Period, timedelta] = {
    "5minute": timedelta(minutes=5),
    "hour": timedelta(hours=1),
    "day": timedelta(days=1),
    "week": timedelta(weeks=1),
    "month": timedelta(days=28),
}
# The longest time span each period is picked for by default.
_AUTO_PERIOD_MAX_SPAN: list[tuple[timedelta, _Period]] = [
    (timedelta(hours=6), "5minute"),
    (timedelta(days=2), "hour"),
    (timedelta(days=62), "day"),
    (timedelta(days=366), "week"),
]
# The most state change rows returned per call, shared between the entities.
_MAX_STATE_ROWS = 100
# How long to wait for the recorder to write pending state changes.
_COMMIT_TIMEOUT = 5
# The most attribute JSON returned per call, in CSV characters, shared between
# the entities.
_MAX_ATTRIBUTES_SIZE = 32 * 1024
_NO_HISTORY = "No history is recorded for this ID."
_NO_STATISTICS = "No statistics are recorded for this ID."
_NOT_RECORDED = "The recorder is set up to not record this entity."
# The recorder stores a removed entity without a state. A state can be an
# empty string, so a removal is shown with this marker instead.
_REMOVED = "<removed>"
_NOT_RECORDED_ANYMORE = (
    "The recorder is set up to not record this entity anymore, so later changes "
    "are missing."
)
_SEARCH_LIMIT = 20
_UNIT_CLASSES = sorted(
    unit_class for unit_class in statistics.UNIT_CLASS_TO_UNIT_CONVERTER if unit_class
)


def _auto_period(span: timedelta, short_term_available: bool) -> _Period:
    """Return a statistics period that gives a compact result for the span."""
    for max_span, period in _AUTO_PERIOD_MAX_SPAN:
        if span <= max_span and (period != "5minute" or short_term_available):
            return period
    return "month"


def _format_time(
    timestamp: float, timespec: Literal["seconds", "milliseconds"] = "seconds"
) -> str:
    """Format a timestamp as a local ISO 8601 datetime."""
    return dt_util.as_local(dt_util.utc_from_timestamp(timestamp)).isoformat(
        timespec=timespec
    )


def _format_number(value: float | None) -> str:
    """Format a statistics value compactly."""
    return "" if value is None else f"{value:.6g}"


def _to_csv(header: list[str], rows: list[list[str]]) -> str:
    """Return the rows as CSV."""
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return output.getvalue()


def _requested_attributes(
    shared_attributes: str | None, attribute_names: list[str]
) -> dict[str, Any]:
    """Return the requested attributes from the recorded attributes JSON."""
    try:
        all_attributes = (
            json_loads_object(shared_attributes) if shared_attributes else {}
        )
    except ValueError:
        # Old or damaged rows can hold attributes that are not an object.
        all_attributes = {}
    return {
        name: all_attributes[name] for name in attribute_names if name in all_attributes
    }


def _add_attributes(
    rows: list[Row],
    csv_rows: list[list[str]],
    attribute_names: list[str],
    previous: dict[str, Any] | None,
    max_size: int,
    truncated: bool,
) -> tuple[list[list[str]], bool]:
    """Add the requested attributes to the CSV rows, oldest first.

    Updates where only other attributes changed are left out, compared with
    the previous attributes, which are those of the row before the first one.
    When the attributes are larger than max_size, the newest rows are kept and
    the second value is True.
    """
    kept: list[list[str]] = []
    attributes: dict[str, Any] = {}
    for row, csv_row in zip(rows, csv_rows, strict=True):
        attributes = _requested_attributes(row[4], attribute_names)
        state_changed = row[3] is None or row[3] == row[0]
        if not state_changed and attributes == previous:
            continue
        previous = attributes
        kept.append([*csv_row, json_dumps(attributes) if attributes else ""])
    if truncated and not kept and csv_rows:
        # Keep the newest row, so a next call can continue from it.
        kept.append([*csv_rows[-1], json_dumps(attributes) if attributes else ""])

    size = 0
    for index in range(len(kept) - 1, -1, -1):
        # The CSV writer quotes the JSON and doubles each quote in it.
        if attributes_json := kept[index][3]:
            size += len(attributes_json) + attributes_json.count('"') + 2
        # The newest row is always kept, so a next call can continue from it.
        if size > max_size and index < len(kept) - 1:
            return kept[index + 1 :], True
    return kept, False


def _get_state_changes(
    session: Session,
    metadata_id: int | None,
    start_time: datetime,
    end_time: datetime,
    attribute_names: list[str],
    excluded: bool,
    max_rows: int,
    max_attributes_size: int,
) -> JsonObjectType:
    """Fetch and format the recorded state changes of an entity."""
    if metadata_id is None:
        return {"error": _NOT_RECORDED if excluded else _NO_HISTORY}

    stmt: Select = select(
        States.last_updated_ts, States.state, States.context_id_bin
    ).filter(
        States.metadata_id == metadata_id,
        States.last_updated_ts >= start_time.timestamp(),
        States.last_updated_ts < end_time.timestamp(),
    )
    if attribute_names:
        stmt = stmt.add_columns(
            States.last_changed_ts, SHARED_ATTR_OR_LEGACY_ATTRIBUTES
        ).outerjoin(
            StateAttributes, States.attributes_id == StateAttributes.attributes_id
        )
    else:
        # Leave out the updates where only the attributes changed.
        stmt = stmt.filter(
            (States.last_changed_ts == States.last_updated_ts)
            | States.last_changed_ts.is_(None)
        )
    # The newest rows are kept when there are more than the limit.
    rows: list[Row] = list(
        session.execute(
            stmt.order_by(States.last_updated_ts.desc(), States.state_id.desc()).limit(
                max_rows + 1
            )
        )
    )
    truncated = len(rows) > max_rows
    # The attributes of the row before the first returned one, to compare with.
    previous_attributes: dict[str, Any] | None = None
    if truncated and attribute_names:
        previous_attributes = _requested_attributes(rows[max_rows][4], attribute_names)
    rows = rows[:max_rows]
    rows.reverse()

    start_row: Row | None = None
    if not truncated:
        start_stmt: Select = select(States.state).filter(
            States.metadata_id == metadata_id,
            States.last_updated_ts < start_time.timestamp(),
        )
        if attribute_names:
            start_stmt = start_stmt.add_columns(
                SHARED_ATTR_OR_LEGACY_ATTRIBUTES
            ).outerjoin(
                StateAttributes, States.attributes_id == StateAttributes.attributes_id
            )
        start_row = session.execute(
            start_stmt.order_by(
                States.last_updated_ts.desc(), States.state_id.desc()
            ).limit(1)
        ).first()
        if start_row is not None and attribute_names:
            previous_attributes = _requested_attributes(start_row[1], attribute_names)
    csv_rows = [
        [
            # Milliseconds, so a call with end_time set to the time of the
            # first row continues where this one stopped.
            _format_time(row[0], "milliseconds"),
            _REMOVED if row[1] is None else row[1],
            bytes_to_ulid_or_none(row[2]) or "",
        ]
        for row in rows
    ]
    if attribute_names:
        csv_rows, size_truncated = _add_attributes(
            rows,
            csv_rows,
            attribute_names,
            previous_attributes,
            max_attributes_size,
            truncated,
        )
        truncated = truncated or size_truncated

    state_at_start: str | None = None
    if not truncated and start_row is not None:
        state_at_start = _REMOVED if start_row[0] is None else start_row[0]

    result: dict[str, Any] = {}
    if excluded:
        result["note"] = _NOT_RECORDED_ANYMORE
    if state_at_start is not None:
        result["state_at_start"] = state_at_start
    header = ["time", "state", "context_id"]
    if attribute_names:
        header.append("attributes")
    result["csv"] = _to_csv(header, csv_rows)
    if truncated:
        result["truncated"] = True
    return result


def _get_history(
    hass: HomeAssistant,
    start_time: datetime,
    end_time: datetime,
    statistic_ids: list[str],
    period: _Period,
    fall_back_to_hour: bool,
    attribute_names: list[str],
    excluded_entity_ids: set[str],
    no_state_class_entity_ids: set[str],
) -> JsonObjectType:
    """Fetch and format the statistics and state changes in the recorder executor.

    IDs with statistics get their long-term statistics. Entities without
    statistics get their recorded state changes.
    """
    metadata = statistics.get_metadata(hass, statistic_ids=set(statistic_ids))
    statistic_types: dict[str, list[_StatisticType]] = {}
    for statistic_id, (_, meta) in metadata.items():
        # An entity that only has statistics left from when it had a state
        # class gets its state changes.
        if statistic_id in no_state_class_entity_ids:
            continue
        types = statistic_types[statistic_id] = []
        if meta["mean_type"] is StatisticMeanType.ARITHMETIC:
            types.extend(["mean", "min", "max"])
        elif meta["mean_type"] is StatisticMeanType.CIRCULAR:
            types.append("mean")
        if meta["has_sum"]:
            types.append("change")

    def query(
        query_period: _Period, ids: set[str]
    ) -> dict[str, list[statistics.StatisticsRow]]:
        return statistics.statistics_during_period(
            hass,
            start_time,
            # The recorder moves the end time to the next period boundary, which
            # includes the period that starts at end_time.
            end_time - timedelta(microseconds=1),
            ids,
            query_period,
            None,
            {stat_type for types in statistic_types.values() for stat_type in types},
        )

    rows: dict[str, list[statistics.StatisticsRow]] = {}
    hourly_ids: set[str] = set()
    if statistic_types:
        rows = query(period, set(statistic_types))
        # Some statistics, such as imported ones, only have hourly rows.
        if fall_back_to_hour and (
            missing := {
                statistic_id
                for statistic_id in statistic_types
                if not rows.get(statistic_id)
            }
        ):
            hourly_rows = query("hour", missing)
            hourly_ids = {
                statistic_id
                for statistic_id, statistic_rows in hourly_rows.items()
                if statistic_rows
            }
            rows.update(
                {statistic_id: hourly_rows[statistic_id] for statistic_id in hourly_ids}
            )
    result: dict[str, Any] = {}
    state_entity_ids: list[str] = []
    statistic_ids = list(dict.fromkeys(statistic_ids))
    for statistic_id in statistic_ids:
        # An entity without statistics gets its state changes.
        if (columns := statistic_types.get(statistic_id)) is None:
            if valid_entity_id(statistic_id):
                state_entity_ids.append(statistic_id)
            else:
                result[statistic_id] = {"error": _NO_STATISTICS}
            continue
        meta = metadata[statistic_id][1]
        # Statistics are converted to the unit of the current state when possible.
        unit = statistics.get_display_unit(
            hass, statistic_id, meta["unit_class"], meta["unit_of_measurement"]
        )
        entry: dict[str, Any] = {}
        # Statistics are compiled from the recorded states, so they stop too.
        if statistic_id in excluded_entity_ids:
            entry["note"] = _NOT_RECORDED_ANYMORE
        if unit:
            entry["unit"] = unit
        if statistic_id in hourly_ids:
            entry["period"] = "hour"
        entry["csv"] = _to_csv(
            ["start", *columns],
            [
                [
                    _format_time(row["start"]),
                    *(_format_number(row.get(column)) for column in columns),
                ]
                for row in rows.get(statistic_id, [])
            ],
        )
        result[statistic_id] = entry

    history: dict[str, Any] = {}
    if result:
        history["period"] = period
        history["statistics"] = result
    if state_entity_ids:
        with session_scope(hass=hass, read_only=True) as session:
            metadata_ids = get_instance(hass).states_meta_manager.get_many(
                state_entity_ids, session, False
            )
            # The limits are shared between the entities with recorded states.
            recorded = max(sum(1 for id_ in metadata_ids.values() if id_), 1)
            max_rows = max(_MAX_STATE_ROWS // recorded, 1)
            max_attributes_size = _MAX_ATTRIBUTES_SIZE // recorded
            history["state_changes"] = {
                entity_id: _get_state_changes(
                    session,
                    metadata_ids[entity_id],
                    start_time,
                    end_time,
                    attribute_names,
                    entity_id in excluded_entity_ids,
                    max_rows,
                    max_attributes_size,
                )
                for entity_id in state_entity_ids
            }
    return history


def _statistic_id(value: Any) -> str:
    """Validate an entity ID or the ID of a statistic without an entity."""
    if isinstance(value, str) and (
        valid_entity_id(value) or statistics.valid_statistic_id(value)
    ):
        return value
    raise probatio.Invalid(f"Invalid statistic ID: {value}")


def _parse_time(value: str) -> datetime | None:
    """Parse a datetime string, assuming local time when no offset is given."""
    try:
        parsed = dt_util.parse_datetime(value, raise_on_error=True)
    except ValueError:
        return None
    return dt_util.as_utc(parsed)


class GetHistoryTool(Tool):
    """LLM Tool allowing querying the long-term statistics and state changes."""

    name = "history__get_history"
    title = "Get history"
    description = (
        "Retrieve the history of one or more entities or other statistics as CSV, "
        "with times as ISO 8601 datetimes in local time. Use this to answer "
        "questions about past values, how a value evolved over time, or when an "
        "entity changed. "
        "IDs with long-term statistics return them under 'statistics'. Each row "
        "aggregates one period, such as the mean, min and max of a temperature or "
        "the change of an energy meter. Entities only have statistics when they are "
        "numeric sensors with a state class, and integrations can add statistics "
        "without an entity. history__search_statistics finds them. Statistics are "
        "based on completed recording intervals, but daily, weekly, and monthly "
        "aggregates may be partial. Values are converted to the unit of the entity "
        "when possible. 'unit' gives the unit of the values. A 'period' on a "
        "statistic replaces the period of the result for that statistic. "
        "A 'note' on statistics or state changes says when the entity is not "
        "recorded anymore. "
        "Other entities, and sensors that no longer have a state class, return "
        "their recorded state changes under 'state_changes', oldest first. State changes caused by the "
        "same action share a context_id. "
        f"A state of '{_REMOVED}' means the entity was removed at that time, and "
        "it may have come back later. 'state_at_start' is the last state "
        "recorded before start_time, left out when 'truncated' is set or no "
        "earlier state is recorded. State changes are usually kept for 10 days. "
        f"At most {_MAX_STATE_ROWS} rows are returned per call, split evenly "
        "between the entities, and fewer when they have large attributes: when "
        "'truncated' is set on an entity, these are its newest, and a call with "
        "end_time set to the time of its first row returns earlier ones."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "statistic_ids",
                description=(
                    "Entity IDs, like 'sensor.outside_temperature' or "
                    "'light.kitchen', or the IDs of statistics without an entity, "
                    "like 'opower:electricity'. history__search_statistics finds "
                    "statistics."
                ),
            ): probatio.All(
                [probatio.All(str, _statistic_id)],
                # Each entity gets at least one of the shared state change rows.
                probatio.Length(min=1, max=_MAX_STATE_ROWS),
            ),
            probatio.Optional(
                "start_time",
                description=(
                    "Start of the time span as an ISO 8601 datetime. Local time is "
                    "used when no UTC offset is given (default: 24 hours before "
                    "end_time)."
                ),
            ): str,
            probatio.Optional(
                "end_time",
                description=(
                    "End of the time span as an ISO 8601 datetime. Local time is "
                    "used when no UTC offset is given (default: now)."
                ),
            ): str,
            probatio.Optional(
                "period",
                description=(
                    "The length of each statistics row. 5minute rows are usually "
                    "kept for 10 days (default: picked from the length of the time "
                    "span)."
                ),
            ): probatio.In(list(_PERIOD_LENGTH)),
            probatio.Optional(
                "include_attributes",
                description=(
                    "Names of state attributes, like 'brightness' or "
                    "'current_temperature', to add to each state change as JSON. "
                    "Updates where only these attributes changed are added too. "
                    "Statistics do not include attributes."
                ),
                default=[],
            ): [str],
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Query the long-term statistics and state changes."""
        args = self.parameters(tool_input.tool_args)

        end_time = (
            _parse_time(args["end_time"]) if "end_time" in args else dt_util.utcnow()
        )
        if end_time is None:
            return ToolResult(data={"error": "Invalid end_time"}, error=True)

        start_time = (
            _parse_time(args["start_time"])
            if "start_time" in args
            else end_time - _DEFAULT_TIME_SPAN
        )
        if start_time is None:
            return ToolResult(data={"error": "Invalid start_time"}, error=True)

        if start_time >= end_time:
            return ToolResult(
                data={"error": "start_time must be before end_time"}, error=True
            )

        span = end_time - start_time
        auto_period = "period" not in args
        period: _Period = args.get("period") or _auto_period(
            span,
            # The recorder purges short-term statistics after keep_days.
            start_time
            >= dt_util.utcnow() - timedelta(days=get_instance(hass).keep_days),
        )
        if span / _PERIOD_LENGTH[period] > _MAX_ROWS:
            return ToolResult(
                data={
                    "error": (
                        f"The time span has more than {_MAX_ROWS} {period} rows. "
                        "Use a longer period or a shorter time span."
                    )
                },
                error=True,
            )

        statistic_ids: list[str] = args["statistic_ids"]
        recorder = get_instance(hass)
        # Wait for pending state changes to be written, so the newest are included.
        # A busy recorder, such as one that is migrating, is only waited for briefly.
        if commit_future := recorder.async_get_commit_future():
            try:
                async with asyncio.timeout(_COMMIT_TIMEOUT):
                    await commit_future
            except TimeoutError:
                pass
        result = await recorder.async_add_executor_job(
            _get_history,
            hass,
            start_time,
            end_time,
            statistic_ids,
            period,
            auto_period and period == "5minute",
            args["include_attributes"],
            {
                statistic_id
                for statistic_id in statistic_ids
                if valid_entity_id(statistic_id)
                and not is_entity_recorded(hass, statistic_id)
            },
            {
                statistic_id
                for statistic_id in statistic_ids
                if (state := hass.states.get(statistic_id)) is not None
                and SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes
            },
        )
        return ToolResult(data={"result": result})


class SearchStatisticsTool(Tool):
    """LLM Tool to search the long-term statistics."""

    name = "history__search_statistics"
    title = "Search statistics"
    description = (
        "Search the long-term statistics, also those without an entity, like the "
        "meters of a utility. A statistic with has_sum is a meter that counts up, "
        "like the energy used. A statistic with has_mean is a measurement, like a "
        "power or a temperature. Use the statistic_id with history__get_history "
        "or in the energy preferences. Returns at most "
        f"{_SEARCH_LIMIT} statistics per call."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "query",
                description=(
                    "Text to find in the statistic name, entity alias or ID, "
                    "case-insensitive."
                ),
            ): probatio.All(str, probatio.Strip, probatio.NonEmpty()),
            probatio.Optional(
                "unit_class",
                description=(
                    "The kind of unit. The energy dashboard uses energy and volume "
                    "for meters, and power and volume_flow_rate for rates."
                ),
            ): probatio.In(_UNIT_CLASSES),
            probatio.Optional(
                "statistic_type",
                description="sum for meters, mean for measurements.",
            ): probatio.In(["sum", "mean"]),
            probatio.Optional(
                "offset",
                description=(
                    "Number of results to skip. Use the next_offset of the "
                    "previous result."
                ),
                default=0,
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=0)),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Search the long-term statistics."""
        args = self.parameters(tool_input.tool_args)
        query: str | None = args["query"].casefold() if "query" in args else None
        unit_class: str | None = args.get("unit_class")
        offset: int = args["offset"]

        ent_reg = er.async_get(hass)
        matches: list[tuple[int, str, str, JsonObjectType]] = []
        for item in await statistics.async_list_statistic_ids(
            hass, statistic_type=args.get("statistic_type")
        ):
            if unit_class is not None and item["unit_class"] != unit_class:
                continue
            statistic_id: str = item["statistic_id"]
            # Statistics of entities have no name of their own
            name: str | None = item["name"] or (
                state.name if (state := hass.states.get(statistic_id)) else None
            )
            rank = (
                0
                if query is None
                else rank_name_match(
                    query,
                    (name,) if name else (),
                    er.async_get_entity_aliases(hass, entry)
                    if (entry := ent_reg.async_get(statistic_id))
                    else (),
                    (statistic_id,),
                )
            )
            if rank is None:
                continue
            matches.append(
                (
                    rank,
                    (name or statistic_id).casefold(),
                    statistic_id,
                    {
                        "statistic_id": statistic_id,
                        "name": name,
                        "source": item["source"],
                        "unit": item["display_unit_of_measurement"],
                        "unit_class": item["unit_class"],
                        "has_sum": item["has_sum"],
                        "has_mean": item["mean_type"] is not StatisticMeanType.NONE,
                    },
                )
            )
        # Best matches first, like search__search
        matches.sort(key=lambda match: match[:3])

        result: JsonObjectType = {
            "statistics": [
                match[3] for match in matches[offset : offset + _SEARCH_LIMIT]
            ],
            "total": len(matches),
        }
        if (next_offset := offset + _SEARCH_LIMIT) < len(matches):
            result["next_offset"] = next_offset
        return ToolResult(data=result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the history LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetHistoryTool(), SearchStatisticsTool()])
