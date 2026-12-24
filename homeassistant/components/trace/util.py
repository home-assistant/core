"""Support for script and automation tracing and debugging."""

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.limited_size_dict import LimitedSizeDict

from .const import DATA_TRACE, DATA_TRACE_STORE, DATA_TRACES_RESTORED
from .models import (
    TRACE_BUCKET_KEYS,
    ActionTrace,
    BaseTrace,
    RestoredTrace,
    TraceBuckets,
    TraceData,
)

_LOGGER = logging.getLogger(__name__)


async def async_get_trace(hass: HomeAssistant, key: str, run_id: str) -> dict[str, Any]:
    """Return the requested trace."""
    # Restore saved traces if not done
    await async_restore_traces(hass)

    trace_bucket = hass.data[DATA_TRACE][key]
    trace = trace_bucket.get(run_id)
    if trace is None:
        raise KeyError(run_id)
    return trace.as_extended_dict()


async def async_list_contexts(
    hass: HomeAssistant, key: str | None
) -> dict[str, dict[str, str]]:
    """List contexts for which we have traces."""
    # Restore saved traces if not done
    await async_restore_traces(hass)

    values: Mapping[str, TraceBuckets | None] | TraceData
    if key is not None:
        values = {key: hass.data[DATA_TRACE].get(key)}
    else:
        values = hass.data[DATA_TRACE]

    def _trace_id(run_id: str, key: str) -> dict[str, str]:
        """Make trace_id for the response."""
        domain, item_id = key.split(".", 1)
        return {"run_id": run_id, "domain": domain, "item_id": item_id}

    return {
        trace.context.id: _trace_id(trace.run_id, key)
        for key, trace_bucket in values.items()
        if trace_bucket is not None
        for trace in trace_bucket.all_traces()
    }


def _get_debug_traces(hass: HomeAssistant, key: str) -> list[dict[str, Any]]:
    """Return a serializable list of debug traces for a script or automation."""
    if trace_bucket := hass.data[DATA_TRACE].get(key):
        return [trace.as_short_dict() for trace in trace_bucket.all_traces()]
    return []


async def async_list_traces(
    hass: HomeAssistant, wanted_domain: str, wanted_key: str | None
) -> list[dict[str, Any]]:
    """List traces for a domain."""
    # Restore saved traces if not done already
    await async_restore_traces(hass)

    if not wanted_key:
        traces: list[dict[str, Any]] = []
        for key in hass.data[DATA_TRACE]:
            domain = key.split(".", 1)[0]
            if domain == wanted_domain:
                traces.extend(_get_debug_traces(hass, key))
    else:
        traces = _get_debug_traces(hass, wanted_key)

    return traces


def _create_trace_buckets(
    size_limit: int | None = None,
) -> TraceBuckets:
    return TraceBuckets(
        buckets={
            bucket_key: LimitedSizeDict(size_limit=size_limit)
            for bucket_key in TRACE_BUCKET_KEYS
        }
    )


def async_store_trace(
    hass: HomeAssistant,
    trace: ActionTrace,
    stored_traces: int,
) -> None:
    """Store a newly-created trace in its initial bucket."""
    if not (key := trace.key):
        return

    traces = hass.data[DATA_TRACE]
    if key not in traces:
        traces[key] = _create_trace_buckets(stored_traces)

    trace_buckets = traces[key]
    trace_buckets.set_size_limit(stored_traces)

    trace_buckets.buckets[trace.bucket_key()][trace.run_id] = trace


def async_move_trace_to_final_bucket(hass: HomeAssistant, trace: ActionTrace) -> None:
    """Move a stopped trace from running to its final outcome bucket."""
    if trace.not_triggered or not trace.key:
        return

    trace_buckets = hass.data[DATA_TRACE].get(trace.key)
    if trace_buckets is None:
        return

    running = trace_buckets.buckets["running"]
    if running.get(trace.run_id) is trace:
        del running[trace.run_id]

    # Keep buckets in start order, so runs that finish out of order are evicted
    # in the same order before and after a restart
    bucket = trace_buckets.buckets[trace.bucket_key()]
    started_later: list[BaseTrace] = []
    for later in reversed(bucket.values()):
        if later.timestamp_start <= trace.timestamp_start:
            break
        started_later.append(later)
    for later in started_later:
        del bucket[later.run_id]

    bucket[trace.run_id] = trace
    for later in reversed(started_later):
        bucket[later.run_id] = later


def _async_store_restored_trace(hass: HomeAssistant, trace: RestoredTrace) -> None:
    """Store a restored trace and move it to the end of its bucket."""
    key = trace.key
    traces = hass.data[DATA_TRACE]

    if key not in traces:
        traces[key] = _create_trace_buckets()

    bucket = traces[key].buckets[trace.bucket_key()]
    bucket[trace.run_id] = trace
    bucket.move_to_end(trace.run_id, last=False)


async def async_restore_traces(hass: HomeAssistant) -> None:
    """Restore saved traces."""
    if DATA_TRACES_RESTORED in hass.data:
        return

    hass.data[DATA_TRACES_RESTORED] = True

    store = hass.data[DATA_TRACE_STORE]
    try:
        restored_traces = await store.async_load() or {}
    except HomeAssistantError:
        _LOGGER.exception("Error loading traces")
        restored_traces = {}

    for key, traces in restored_traces.items():
        # Add stored traces in reversed order to prioritize the newest traces
        for json_trace in reversed(traces):
            try:
                trace = RestoredTrace(json_trace)
            # Catch any exception to not blow up if the stored trace is invalid
            except Exception:
                _LOGGER.exception("Failed to restore trace")
                continue

            if (trace_buckets := hass.data[DATA_TRACE].get(key)) is not None:
                bucket = trace_buckets.buckets[trace.bucket_key()]
                if bucket.size_limit is not None and len(bucket) >= bucket.size_limit:
                    continue

            _async_store_restored_trace(hass, trace)
