"""LLM tools for the system_log integration."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain
import logging
import re
from typing import Any, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.const import KEY_DATA_LOGGING
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    mask_secrets_in_text,
    parse_datetime_as_utc,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType

from . import LogErrorHandler
from .const import DOMAIN

_LOG_LEVELS = ["error", "warning", "critical"]
_DEFAULT_LIMIT = 25
_MAX_LIMIT = 50

# Lines read from each source, from one end of the time window
LOG_QUERY_READ_LINES = 2000
# More lines are read, up to this number, when the lines read cannot tell
# where the page ends
LOG_QUERY_MAX_READ_LINES = 64000
# Characters of the messages on a page, more records go to the next page
LOG_QUERY_MAX_CHARACTERS = 10000
# Long messages keep the first line with the logger, and the end of a
# traceback with the innermost frames and the exception
_LOG_QUERY_RECORD_START_CHARACTERS = 300
_LOG_QUERY_RECORD_END_CHARACTERS = 700
# Logging threads can write records in another order than they were created,
# so lines after the last one read can hold records this much older
_LOG_QUERY_ORDER_MARGIN = timedelta(milliseconds=100)
_LOG_QUERY_DEFAULT_SPAN = timedelta(minutes=15)
_LOG_QUERY_DEFAULT_LIMIT = 100
_LOG_QUERY_MAX_LIMIT = 500
_TOO_MANY_LINES = "Too many log lines around this time, records can be missing"
_LOG_QUERY_LEVELS = ["debug", "info", "warning", "error", "critical"]

# Records without a UTC offset are matched too, so they can be skipped
_RECORD_START = re.compile(
    r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}(?:[+-]\d{2}:\d{2})?) "
)
_RECORD_LEVEL = re.compile(r"(DEBUG|INFO|WARNING|ERROR|CRITICAL) ")
_LEVEL_NUMBERS = logging.getLevelNamesMapping()


def _filter_log_entries(
    log_entries: list[dict[str, Any]],
    level: str | None = None,
    logger: str | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    """Filter and limit raw log entries."""
    predicates: list[Callable[[dict[str, Any]], bool]] = []

    if level:
        predicates.append(lambda entry: entry["level"].lower() == level)

    if logger and (logger_lower := logger.strip().lower()):
        predicates.append(
            lambda entry: (
                logger_lower in entry["name"].lower()
                or logger_lower in str(entry["source"][0]).lower()
            )
        )

    if predicates:
        log_entries = [
            entry
            for entry in log_entries
            if all(predicate(entry) for predicate in predicates)
        ]

    return log_entries[:limit]


def _format_entry(entry: dict[str, Any], include_traceback: bool) -> JsonObjectType:
    """Format a single raw log entry for LLM consumption."""
    source = entry["source"]
    entry_dict: JsonObjectType = {
        "name": entry["name"],
        "message": list(entry["message"]),
        "level": entry["level"],
        "source": list(source) if isinstance(source, (tuple, list)) else source,
        "count": entry["count"],
        "timestamp": dt_util.utc_from_timestamp(entry["timestamp"]).isoformat(),
        "first_occurred": dt_util.utc_from_timestamp(
            entry["first_occurred"]
        ).isoformat(),
    }
    if include_traceback and (exception := entry.get("exception")):
        entry_dict["exception"] = exception
    return entry_dict


class SystemLogGetEntriesTool(Tool):
    """LLM Tool allowing querying the system log."""

    name = "system_log__get_entries"
    title = "Get system log entries"
    description = (
        "Retrieve recent system log errors and warnings from Home Assistant. "
        "This inspects the in-memory system log, which only records WARNING, ERROR, "
        "and CRITICAL events (not DEBUG or INFO). Can filter by log level, integration "
        "or logger name, and choose whether to include full exception tracebacks."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "level",
                description="Filter by log level. Allowed values: 'error', 'warning', 'critical'.",
            ): probatio.All(str, probatio.Lower, probatio.In(_LOG_LEVELS)),
            probatio.Optional(
                "logger",
                description=(
                    "Filter by integration domain or logger name (case-insensitive "
                    "substring match, e.g. 'zwave_js', 'hue', 'automation')."
                ),
            ): str,
            probatio.Optional(
                "limit",
                description=f"Maximum number of log entries to return (default: {_DEFAULT_LIMIT}, max: {_MAX_LIMIT}).",
                default=_DEFAULT_LIMIT,
            ): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=_MAX_LIMIT)
            ),
            probatio.Optional(
                "include_traceback",
                description=(
                    "Whether to include full Python exception stack traces in the "
                    "returned entries (default: false)."
                ),
                default=False,
            ): probatio.All(probatio.Boolean(), bool),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Query the system log."""
        handler: LogErrorHandler | None = hass.data.get(DOMAIN)
        if handler is None:
            return ToolResult(
                data={"error": "System log integration is not loaded."}, error=True
            )

        args = self.parameters(tool_input.tool_args)
        filtered_entries = _filter_log_entries(
            handler.records.to_list(),
            level=args.get("level"),
            logger=args.get("logger"),
            limit=args["limit"],
        )
        include_traceback: bool = args["include_traceback"]
        return ToolResult(
            data={
                "result": [
                    _format_entry(entry, include_traceback)
                    for entry in filtered_entries
                ]
            }
        )


@dataclass(slots=True)
class _LogRecord:
    """A log record with the lines that continue it, like a traceback."""

    time: datetime
    message: str
    level: int | None


def _parse_log_records(lines: list[str]) -> list[_LogRecord]:
    """Parse log lines into records, oldest first.

    Records without a UTC offset are skipped, as they cannot be sorted
    against other sources.
    """
    records: list[_LogRecord] = []
    # Joined once per record, a record can have thousands of lines
    messages: list[list[str]] = []
    message_lines: list[str] | None = None
    for line in lines:
        line = mask_secrets_in_text(line)
        if match := _RECORD_START.match(line):
            time = datetime.fromisoformat(match[1])
            if time.tzinfo is None:
                message_lines = None
                continue
            message = line[match.end() :]
            level = (
                _LEVEL_NUMBERS[level_match[1]]
                if (level_match := _RECORD_LEVEL.match(message))
                else None
            )
            records.append(_LogRecord(time, message, level))
            message_lines = [message]
            messages.append(message_lines)
        elif message_lines is not None:
            message_lines.append(line)
    for record, message_lines in zip(records, messages, strict=True):
        record.message = "\n".join(message_lines)
    return records


def _read_log_file(
    path: str, start_time: datetime, end_time: datetime, lines: int, newest: bool
) -> list[str]:
    """Return lines of the log file from the first record at the start time.

    The oldest lines are returned, or the newest records until the end time
    that have at least this number of lines together.
    """
    result: list[str] = []
    # Whole records are dropped, so a long record keeps its first line.
    # A record keeps its last lines when it has more lines than this number.
    records: deque[tuple[str, deque[str]]] = deque()
    count = 0
    # Records written after the end time can be older than it
    last_time = end_time + _LOG_QUERY_ORDER_MARGIN
    keep = False
    try:
        with open(path, encoding="utf-8", errors="replace") as log_file:
            for line in log_file:
                is_record = False
                if (match := _RECORD_START.match(line)) and (
                    time := datetime.fromisoformat(match[1])
                ).tzinfo:
                    if newest and time > last_time:
                        break
                    is_record = True
                    # The lines that continue a record follow it
                    keep = (
                        start_time <= time <= end_time
                        if newest
                        else bool(count) or time >= start_time
                    )
                elif newest and match is not None:
                    # The lines of a skipped record are not part of the one before
                    keep = False
                if not keep:
                    continue
                line = line.rstrip("\n")
                if not newest:
                    result.append(line)
                    count += 1
                    if count >= lines:
                        break
                    continue
                if is_record:
                    records.append((line, deque(maxlen=lines - 1)))
                    count += 1
                else:
                    more_lines = records[-1][1]
                    if len(more_lines) < lines - 1:
                        count += 1
                    more_lines.append(line)
                while count - 1 - len(records[0][1]) >= lines:
                    count -= 1 + len(records.popleft()[1])
    except OSError as err:
        raise HomeAssistantError("Could not read the log file") from err
    return [
        *result,
        *chain.from_iterable((line, *more_lines) for line, more_lines in records),
    ]


def _complete_until(
    times: list[datetime], start_time: datetime, end_time: datetime, newest: bool
) -> datetime | None:
    """Return the time until which a source that has more lines is complete.

    The times are those of the records read, in the order they were read.
    With the newest first, the source is complete from the time returned.
    Return None when no record in the time window is inside the complete part.
    """
    if not times:
        return None
    if newest:
        complete = max(times[0], min(times) + _LOG_QUERY_ORDER_MARGIN)
        last_time = max((time for time in times if time <= end_time), default=end_time)
        return complete if complete < last_time else None
    # The last record read can miss lines and moves to the next page
    complete = min(times[-1], max(times) - _LOG_QUERY_ORDER_MARGIN)
    first_time = min((time for time in times if time >= start_time), default=start_time)
    return complete if complete > first_time else None


def _shorten(message: str) -> str:
    """Shorten a long message in the middle."""
    left_out = (
        len(message)
        - _LOG_QUERY_RECORD_START_CHARACTERS
        - _LOG_QUERY_RECORD_END_CHARACTERS
    )
    if left_out <= 0:
        return message
    return (
        f"{message[:_LOG_QUERY_RECORD_START_CHARACTERS]}\n"
        f"… {left_out} characters left out …\n"
        f"{message[-_LOG_QUERY_RECORD_END_CHARACTERS:]}"
    )


class SystemLogGetLogsTool(Tool):
    """LLM Tool querying the logs of one or more sources."""

    name = "system_log__get_logs"
    title = "Get logs"
    description = (
        "Read the full logs in a time window, merged into one timeline. This "
        "includes INFO and DEBUG records. Use system_log__get_entries first for "
        "a summary of Home Assistant errors and warnings. Use this tool to see "
        "what happened around a specific time, or to find the cause of an error. "
        "Records are sorted oldest first, with times in local time, starting at "
        "start_time. Set newest_first to read back from end_time instead, for "
        "example to find the last errors. Long messages are shortened in the "
        "middle, and values that look like credentials are masked. If "
        "'next_start_time' is set, the records stop before it: call the tool "
        "again with it as start_time to read the records after. With "
        "newest_first, 'next_end_time' is set instead: call the tool again with "
        "it as end_time to read the records before."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    def __init__(self, sources: dict[str, str], default_sources: list[str]) -> None:
        """Initialize the tool with the descriptions of the sources by name."""
        self._default_sources = default_sources
        self.parameters = probatio.Schema(
            {
                probatio.Optional(
                    "source",
                    description=(
                        "Logs to read (default: "
                        f"{', '.join(self._default_sources)}). Available: "
                        + ", ".join(
                            f"{name} ({description})"
                            for name, description in sources.items()
                        )
                    ),
                ): probatio.All([probatio.In(list(sources))], probatio.Length(min=1)),
                probatio.Optional(
                    "start_time",
                    description=(
                        "Start of the time window as an ISO 8601 datetime. Local "
                        "time is used when no UTC offset is given (default: 15 "
                        "minutes before end_time)."
                    ),
                ): str,
                probatio.Optional(
                    "end_time",
                    description=(
                        "End of the time window as an ISO 8601 datetime. Local "
                        "time is used when no UTC offset is given (default: now)."
                    ),
                ): str,
                probatio.Optional(
                    "level",
                    description=(
                        "Minimum log level. Records without a level are always "
                        "included."
                    ),
                ): probatio.All(str, probatio.Lower, probatio.In(_LOG_QUERY_LEVELS)),
                probatio.Optional(
                    "contains",
                    description=(
                        "Only return records that contain this text (case-"
                        "insensitive). Matches the logger name and the message, "
                        "including tracebacks."
                    ),
                ): str,
                probatio.Optional(
                    "limit",
                    description=(
                        "Maximum number of records to return from the start of "
                        "the time window, or from its end with newest_first. "
                        "Records with the same time as the last "
                        "one are also returned "
                        f"(default: {_LOG_QUERY_DEFAULT_LIMIT}, max: "
                        f"{_LOG_QUERY_MAX_LIMIT})."
                    ),
                    default=_LOG_QUERY_DEFAULT_LIMIT,
                ): probatio.All(
                    probatio.Coerce(int),
                    probatio.Range(min=1, max=_LOG_QUERY_MAX_LIMIT),
                ),
                probatio.Optional(
                    "newest_first",
                    description=(
                        "Return the newest records of the time window, sorted "
                        "newest first (default: false)."
                    ),
                    default=False,
                ): probatio.All(probatio.Boolean(), bool),
            }
        )

    async def async_read_source(
        self,
        hass: HomeAssistant,
        source: str,
        start_time: datetime,
        end_time: datetime,
        lines: int,
        newest: bool,
    ) -> list[str]:
        """Return the oldest or newest lines of a source in the time window.

        Raise HomeAssistantError when the log cannot be read.
        """
        return await hass.async_add_executor_job(
            _read_log_file,
            hass.data[KEY_DATA_LOGGING],
            start_time,
            end_time,
            lines,
            newest,
        )

    async def _async_read_lines(
        self,
        hass: HomeAssistant,
        source: str,
        start_time: datetime,
        end_time: datetime,
        newest: bool,
    ) -> tuple[list[str], bool]:
        """Return lines of a source in the time window, and if it has more.

        More lines are read while the lines read cannot tell where the page
        ends: a source can return lines after the end time, lines without a
        record, or only records inside the order margin.
        """
        lines = LOG_QUERY_READ_LINES
        while True:
            result = await self.async_read_source(
                hass, source, start_time, end_time, lines, newest
            )
            if len(result) < lines:
                return result, False
            if (
                lines >= LOG_QUERY_MAX_READ_LINES
                or _complete_until(
                    [
                        time
                        for line in result
                        if (match := _RECORD_START.match(line))
                        and (time := datetime.fromisoformat(match[1])).tzinfo
                    ],
                    start_time,
                    end_time,
                    newest,
                )
                is not None
            ):
                return result, True
            lines *= 2

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Query the logs."""
        args = self.parameters(tool_input.tool_args)

        end_time = (
            parse_datetime_as_utc(args["end_time"])
            if "end_time" in args
            else dt_util.utcnow()
        )
        if end_time is None:
            return ToolResult(data={"error": "Invalid end_time"}, error=True)
        start_time = (
            parse_datetime_as_utc(args["start_time"])
            if "start_time" in args
            else end_time - _LOG_QUERY_DEFAULT_SPAN
        )
        if start_time is None:
            return ToolResult(data={"error": "Invalid start_time"}, error=True)
        if start_time > end_time:
            return ToolResult(
                data={"error": "start_time must not be after end_time"}, error=True
            )

        min_level = _LEVEL_NUMBERS[args["level"].upper()] if "level" in args else None
        contains = args.get("contains", "").lower()
        newest_first: bool = args["newest_first"]

        names: list[str] = args.get("source", self._default_sources)
        results = await asyncio.gather(
            *(
                self._async_read_lines(hass, name, start_time, end_time, newest_first)
                for name in names
            ),
            return_exceptions=True,
        )

        errors: dict[str, str] = {}
        # The merged log is complete until this time, as a source that reached
        # the line limit has no records after its last one. With the newest
        # first, it is complete from this time.
        complete_end: datetime | None = None
        merged: list[tuple[str, _LogRecord]] = []
        for name, result in zip(names, results, strict=True):
            if isinstance(result, HomeAssistantError):
                errors[name] = str(result)
                continue
            if isinstance(result, BaseException):
                raise result
            lines, has_more = result
            records = _parse_log_records(lines)
            if has_more and not records:
                errors[name] = _TOO_MANY_LINES
            if has_more and records:
                times = [record.time for record in records]
                source_end = _complete_until(times, start_time, end_time, newest_first)
                if source_end is None:
                    errors[name] = _TOO_MANY_LINES
                if source_end is None and newest_first:
                    # Keep the records of the last time, so the next page
                    # ends earlier
                    source_end = max(
                        (time for time in times if time <= end_time), default=end_time
                    ) - timedelta(milliseconds=1)
                elif source_end is None:
                    # Keep the records of the first time, so the next page
                    # starts later
                    source_end = min(
                        (time for time in times if time >= start_time),
                        default=start_time,
                    ) + timedelta(milliseconds=1)
                complete_end = (
                    source_end
                    if complete_end is None
                    else max(complete_end, source_end)
                    if newest_first
                    else min(complete_end, source_end)
                )
            merged.extend(
                (name, record)
                for record in records
                if start_time <= record.time <= end_time
                and (
                    min_level is None
                    or record.level is None
                    or record.level >= min_level
                )
                and contains in record.message.lower()
            )
        if complete_end is not None:
            merged = [
                item
                for item in merged
                if (
                    item[1].time > complete_end
                    if newest_first
                    else item[1].time < complete_end
                )
            ]
        merged.sort(key=lambda item: item[1].time, reverse=newest_first)
        for _, record in merged:
            record.message = _shorten(record.message)

        # Add records with the same time together, so pages never split them.
        # The first ones are always added, so the next page starts later.
        end = characters = 0
        while end < min(len(merged), args["limit"]):
            group_end = end + 1
            while (
                group_end < len(merged)
                and merged[group_end][1].time == merged[end][1].time
            ):
                group_end += 1
            group_characters = sum(
                len(record.message) for _, record in merged[end:group_end]
            )
            if end and characters + group_characters > LOG_QUERY_MAX_CHARACTERS:
                break
            characters += group_characters
            end = group_end
        next_time = merged[end][1].time if end < len(merged) else complete_end

        data: JsonObjectType = {
            "records": [
                {
                    "time": dt_util.as_local(record.time).isoformat(
                        timespec="milliseconds"
                    ),
                    "source": name,
                    "message": record.message,
                }
                for name, record in merged[:end]
            ]
        }
        if next_time is not None and start_time <= next_time <= end_time:
            data["next_end_time" if newest_first else "next_start_time"] = (
                dt_util.as_local(next_time).isoformat(timespec="milliseconds")
            )
        if errors:
            data["errors"] = dict(errors.items())
        return ToolResult(data=data)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the system log LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    tools: list[Tool] = [SystemLogGetEntriesTool()]
    # The Supervisor integration provides the logs on Supervisor installations
    if not is_hassio(hass) and KEY_DATA_LOGGING in hass.data:
        tools.append(SystemLogGetLogsTool({"core": "Home Assistant"}, ["core"]))
    return LLMTools(tools=tools)
