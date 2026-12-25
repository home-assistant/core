"""Shared constants for script and automation tracing and debugging."""

from typing import TYPE_CHECKING

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.storage import Store

    from .models import TraceData


ATTR_ITEM_ID = "item_id"
ATTR_RUN_ID = "run_id"
CONF_STORED_TRACES = "stored_traces"
DATA_TRACE: HassKey[TraceData] = HassKey("trace")
DATA_TRACE_STORE: HassKey[Store[dict[str, list]]] = HassKey("trace_store")
DATA_TRACES_RESTORED: HassKey[bool] = HassKey("trace_traces_restored")
DEFAULT_STORED_TRACES = 5  # Stored traces per outcome bucket of a script or automation
TRACE_DOMAINS = ("automation", "script")
