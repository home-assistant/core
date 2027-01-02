"""Diagnostics support for LaMetric."""

import json
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .coordinator import LaMetricConfigEntry

TO_REDACT = {
    "device_id",
    "name",
    "serial_number",
    "ssid",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LaMetricConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    # Round-trip via JSON to trigger serialization
    data = json.loads(coordinator.data.to_json())
    # The settings of a widget are specific to its app and can hold anything,
    # so only its name is included.
    data["apps"] = {
        package: {
            "title": app.title,
            "version": str(app.version),
            "widgets": {
                widget_id: {
                    "index": widget.index,
                    "title": widget.title,
                    "visible": widget.visible,
                }
                for widget_id, widget in app.widgets.items()
            },
        }
        for package, app in coordinator.apps.items()
    }
    return async_redact_data(data, TO_REDACT)  # type: ignore[no-any-return]
